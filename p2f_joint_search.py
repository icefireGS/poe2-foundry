"""Bounded cross-slot search. Only the integer solver can approve a basket."""

import math
import re
import time

import p2f_purchase_depth as depth
import p2f_purchase_evidence as evidence
import p2f_weapon_sets as ws
from p2f_purchase_solver import ATTR, RES, RUNE, solve, spent, units

LABELS = dict(zip(RES, ("火焰", "冰霜", "闪电", "混沌")))
SLOTS = ("头盔", "手套", "胸甲", "鞋子", "项链", "左戒", "右戒", "腰带")


def free_holes(slot, worn):
    if slot not in SLOTS[:4]:
        return 0
    if worn.get("socket_kind") in ("jewel", "gem"):
        return 0
    if "holes" in worn:
        return max(0, int(worn["holes"] or 0))
    sockets = worn.get("sockets")
    if not isinstance(sockets, (int, list)):
        return 0
    count = len(sockets) if isinstance(sockets, list) else sockets
    used = worn.get("socketed_items") or []
    if not used and (
        worn.get("rune_mods") or any(str(m).startswith("[符文]") for m in (worn.get("mods") or []))
    ):
        return 0
    return max(0, count - len(used))


def resources(ctx, worn, totals, cap):
    """Reserve each existing socket/choice at most once. This is a search hint only."""
    floors = ctx.get("floors") or {}
    pool = ctx.get("attr_pool") or {}
    active = {k: v for k, v in worn.items() if v and k not in ws.SWAPS}
    for b in ctx.get("bundles", []):
        if b.get("lock") and b["slot"] not in ws.SWAPS:
            active[b["slot"]] = b["options"][b["lock"]]
    req = {
        a: max(
            (ctx.get("extra") or {}).get(a, 0) or 0,
            pool.get("skills", {}).get(a, 0),
            max(
                ((o.get("req") or o.get("live_reqs") or {}).get("req_" + a) or 0 for o in active.values()),
                default=0,
            ),
        )
        for a in ATTR
    }
    remaining = dict(totals)
    for k in RES:
        if k in floors:
            remaining.setdefault(k, 0)
    for src, nodes in pool.get("nodes", {}).items():
        for _ in nodes:
            targets = [
                a
                for a in ATTR
                if remaining.get(a, 0) < req[a]
                and src + a in pool.get("moves", {})
                and min(pool["moves"][src + a]["dps"], pool["moves"][src + a]["ehp"]) >= -0.5
            ]
            if not targets or remaining.get(src, 0) < req[src] + 5:
                break
            dst = max(targets, key=lambda k: req[k] - remaining.get(k, 0))
            remaining[src] -= 5
            remaining[dst] = remaining.get(dst, 0) + 5
    spare = sum(free_holes(k, o) for k, o in active.items())
    funds = math.inf if cap is None else max(0, cap)
    costs = []
    for _ in range(spare):
        offers = []
        for k, code, _, amount, _ in RUNE:
            price = (ctx.get("rates") or {}).get(code)
            gap = max(floors.get(k, 0), 75 if k != "chaos" else 0) - remaining.get(k, 75)
            if price and 0 < price <= funds and gap > 0:
                offers.append((price / min(gap, amount), price, k, amount))
        if not offers:
            break
        _, price, k, amount = min(offers)
        funds -= price
        costs.append(price)
        remaining[k] = remaining.get(k, 75) + amount
    req["spirit"] = max(0, -(pool.get("spirit") or 0))
    return remaining, req, sum(costs)


def free_route(entry, stats, worn, resources):
    available, req, _ = resources
    if (
        (entry["slot"] not in SLOTS and "珠宝" not in entry["slot"])
        or entry.get("weapon")
        or entry.get("swap_role")
    ):
        return
    if not stats:
        return
    if str(entry.get("rarity", "rare")).lower() != "rare":
        return
    from p2f_affix_rules import fits, limits

    caps = limits(entry)
    amounts = {}
    for a in (*ATTR, "spirit"):
        gap = req[a] - available.get(a, 0) + ((worn or {}).get("own") or {}).get(a, 0)
        if not req[a] or gap <= 0:
            continue
        sid = next(
            (
                i
                for i, r in stats.items()
                if i.startswith("explicit.")
                and r.get("key") == ("spirit" if a == "spirit" else a + "_stack")
                and r.get("roll")
            ),
            None,
        )
        if sid and fits([*amounts, sid], stats, caps):
            amounts[sid] = min(math.ceil(gap), int(stats[sid]["roll"]))
    if not amounts:
        return
    return {
        "name": "需求·属性缺口",
        "ids": tuple(amounts),
        "minimums": amounts,
        "loose": False,
        "sort": "",
        "score": 8,
        "caps": caps,
    }


def frontier(rows, width):
    """Pareto layers by damage, survival, cost and individual deficit coverage."""
    result = []
    for row in sorted(rows, key=lambda v: (v[2], -v[3], -v[4])):
        if any(
            x[3] >= row[3] and x[4] >= row[4] and all(a >= b for a, b in zip(x[5], row[5])) for x in result
        ):
            continue
        result.append(row)
    return sorted(result, key=lambda r: -r[0])[:width]


def complementary(s, plans):
    if s.get("goal") not in ("balanced", "offense", "defense") or not plans:
        return
    effort = depth.budget(s.get("profile"))
    cap = math.inf if s["budget"] is None else s["budget"] - spent(s)
    required = {i for i, b in enumerate(s["bundles"]) if b["lock"] is None and b["required"]}
    if len(required) > effort.changes:
        return
    axes = (*ATTR, *RES, *[k for k in s.get("floors", {}) if k not in RES])
    base = {**s.get("global_base", {}), **s["base"]}
    for b in s["bundles"]:
        if b["lock"]:
            for a in axes:
                base[a] = base.get(a, 0) + change(b, b["options"][b["lock"]], a)
    floors = {
        **dict.fromkeys(RES[:3], 75),
        "chaos": min(75, base.get("chaos", 0)),
        **s.get("extra", {}),
        **s.get("floors", {}),
    }
    slack = tuple(base.get(k, 0) - (floors.get(k) or 0) for k in axes)
    slots = {}
    for i, b in enumerate(s["bundles"]):
        if b["lock"] is not None or b["slot"] in ws.SWAPS or b["entry"].get("swap_role"):
            continue
        options = []
        old = b["options"][""].get("global_stats", {})
        for k, o in b["options"].items():
            if not k or k in s["paid"] or k in s["excluded"] or o.get("stale_reserved"):
                continue
            trial = (o.get("fit") or {}).get("trial")
            if not trial or units(o.get("price_ex")) > cap or o.get("random_verified") is False:
                continue
            d, e, c = trial["dps"], trial["ehp"], units(o.get("price_ex"))
            impact = tuple(
                o["delta"].get(a, o.get("global_stats", {}).get(a, 0) - old.get(a, 0)) for a in axes
            )
            options.append((evidence.net(d, e, c, s), ((i, k),), c, d, e, impact))
        if options:
            slots[i] = frontier(options, effort.beam)
    if len(slots) < 2 or not required.issubset(slots):
        return
    seen = {tuple(p["ids"]) for p in plans}
    beam = [(0, (), 0, 0, 0, (0,) * len(axes))]
    candidates = []
    economical = []
    for size in range(1, effort.changes + 1):
        layer = []
        for _, chosen, c, d, e, impact in beam:
            for i, rows in slots.items():
                if chosen and i <= chosen[-1][0]:
                    continue
                for _, pair, price, dd, ee, delta in rows:
                    if c + price > cap or any(k == pair[0][1] for _, k in chosen):
                        continue
                    combined = tuple(a + b for a, b in zip(impact, delta))
                    net = evidence.net(d + dd, e + ee, c + price, s)
                    # Preserve complementary coverage even if a large budget dilutes price.
                    shortage = sum(min(0, a + b) for a, b in zip(slack, combined))
                    score = net + min(0, d + dd, e + ee) * 0.75 + max(-25, shortage * 0.3)
                    layer.append((score, chosen + pair, c + price, d + dd, e + ee, combined))
        if not layer:
            break
        if size == 2 and s.get("div"):
            # A higher cap must not crowd out all economical pairs before the cutoff.
            # Evaluate them with a common balanced price signal in every direction.
            for band in (1, 5, 10):
                ceiling = units(s["div"] * band)
                if not 0 < ceiling <= cap:
                    continue
                comparable = [
                    row
                    for row in layer
                    if row[2] <= ceiling and min(row[3:5]) >= 0 and required.issubset(dict(row[1]))
                ]

                def efficiency(row, ceiling=ceiling):
                    shortage = sum(min(0, a + b) for a, b in zip(slack, row[5]))
                    return (row[3] + row[4]) / 2 - 5 * row[2] / ceiling + max(-25, shortage * 0.3)

                economical.extend(sorted(comparable, key=efficiency, reverse=True)[:3])
        # Preserve both extremes so a trade-off can survive to meet its complement.
        beam = []
        used = set()
        for axis in (3, 4, 0):
            quota = effort.beam // 5 if axis else effort.beam - len(beam)
            for row in sorted(layer, key=lambda r: (-r[axis], r[2])):
                if row[1] not in used:
                    beam.append(row)
                    used.add(row[1])
                    quota -= 1
                    if not quota:
                        break
        if size >= 2:
            candidates.extend(row for row in beam if required.issubset(dict(row[1])))
    deadline = time.monotonic() + effort.probe_seconds
    ordered = sorted(candidates, key=lambda r: (-r[0], r[2]))
    # Keep one inexpensive two-slot solution in play in each price band.
    shortlist = []
    for band in (1, 5, 10):
        ceiling = units(s.get("div", 0) * band)
        row = next((r for r in ordered if len(r[1]) == 2 and r[2] <= ceiling and min(r[3:5]) >= 0), None)
        if row and row not in shortlist:
            shortlist.append(row)
    for _, selection, *_ in (shortlist + economical + ordered)[: effort.final_plans * 2 + len(economical)]:
        if len(plans) >= effort.final_plans or time.monotonic() >= deadline:
            break
        keys = dict(selection)
        ids = tuple(keys.get(i, b["lock"] or "") for i, b in enumerate(s["bundles"]))
        if ids in seen:
            continue
        seen.add(ids)
        # Keep new listings subject to normal eligibility, preference and lock rules.
        fixed = [
            dict(b, required=True, options={"": b["options"][""], k: b["options"][k]})
            if i in keys
            else dict(b, lock=b["lock"] or "")
            for i, (b, k) in enumerate(zip(s["bundles"], ids))
        ]
        try:
            alt = solve(dict(s, bundles=fixed))
        except ValueError as exc:
            if "求解超时" not in str(exc):
                raise
            break
        if (
            alt
            and tuple(alt["ids"]) == ids
            and not alt["changes"]
            and not alt["deferred"]
            and not alt["res_gaps"]
        ):
            plans.append(alt)


def deficits(before, after):
    """Read verified native fields only, including shortages caused by a proposed swap."""
    metrics = after.get("metrics") or after.get("stats") or {}
    attrs = after.get("attributes") or metrics
    old = before.get("metrics") or before.get("stats") or {}
    gaps = {}
    for key in ATTR:
        stat = key.title()
        if attrs.get(stat) is not None and attrs.get("Req" + stat) is not None:
            gaps[key] = attrs["Req" + stat] - attrs[stat]
    for key, label in zip(RES, ("Fire", "Cold", "Lightning", "Chaos")):
        totals = after.get("resTotal") or []
        value = totals[RES.index(key)] if len(totals) > RES.index(key) else metrics.get(label + "Resist")
        if value is not None:
            gaps[key] = (75 if key != "chaos" else old.get("ChaosResist") or 0) - value
    gaps["spirit"] = -(metrics.get("SpiritUnreserved") or 0)
    if metrics.get("HitChance") is not None and metrics["HitChance"] < 100:
        gaps["accuracy"] = 100 - metrics["HitChance"]
    if (old.get("EffectiveMovementSpeedMod") or 0) > (metrics.get("EffectiveMovementSpeedMod") or math.inf):
        gaps["boots_ms"] = 1
    return {k: math.ceil(v) for k, v in gaps.items() if v > 0}


def feedback_routes(s, plans, *, relax=False):
    import p2f_affix_pools as pools
    import p2f_search_planner as planner

    gaps = {}
    boot_gaps = {}
    for p in plans:
        pob = p.get("pob") or {}
        before = pob.get("before", {})
        after = pob.get("after", {})
        missing = deficits(before, after)
        delta = evidence.gain(before,after)
        if delta and min(delta)>=0 and max(delta)>0 and evidence.mana_issue(
                before.get("metrics") or before.get("stats") or {},
                after.get("metrics") or after.get("stats") or {}):
            missing["mana_regen"] = 1
        for k, v in missing.items():
            gaps[k] = max(gaps.get(k, 0), v)
        if evidence.swap_risk(before, pob.get("after", {})):
            # A candidate can cover the original gap at the cost of speed or sustain.
            # Also try repairing that gap on another eligible piece.
            for k, v in deficits(before, before).items():
                if k in RES or k in ATTR or k == "spirit":
                    gaps[k] = max(gaps.get(k, 0), v)
        if "boots_ms" in missing:
            # Replacing the slow boots must also preserve their resistance repair.
            for k, v in deficits(before, before).items():
                if k in RES[:3]:
                    boot_gaps[k] = max(boot_gaps.get(k, 0), v)
    if not gaps:
        return []
    routes = []
    for i, b in enumerate(s["bundles"]):
        entry = b["entry"]
        if (
            b["lock"] is not None
            or (b["slot"] not in SLOTS and "珠宝" not in b["slot"])
            or not b.get("query")
            or entry.get("swap_role")
            or entry.get("weapon")
            or str(entry.get("rarity", "")).lower() != "rare"
        ):
            continue
        local = pools.for_item(s["profile"], entry, b["slot"])
        stats = local.get("item_stats", {})
        baseline = next(((p.get("pob") or {}).get("before") for p in plans if (p.get("pob") or {}).get("before")), {})
        if baseline and "" in b["options"] and any(k in gaps for k in (*RES[:3], *ATTR, "spirit")):
            route = repair_route(dict(entry,slot=b["slot"]), stats, b["options"][""], baseline, economy=relax)
            cap = None if s["budget"] is None else (s["budget"]-spent(s))/10
            if not relax and cap and cap>0 and cap<=(s.get("div") or 0) and b["slot"]=="鞋子":
                from p2f_transition_path import boot_routes
                for control in boot_routes(dict(entry,slot=b["slot"]),stats,b["options"][""],baseline):
                    req=planner.query(b["query"],control,stats,cap)
                    routes.append((False,False,-2,0,0,i,"boot_"+control["sort"],req))
            if not relax and cap and cap>0 and cap<=(s.get("div") or 0) and b["slot"]=="腰带":
                from p2f_transition_path import complement
                rings=[x["options"][""].get("own",{}) for x in s["bundles"]
                       if x["slot"] in ("左戒","右戒") and x["lock"] is None]
                cross=complement(dict(entry,slot=b["slot"]),stats,b["options"][""],baseline,rings)
                if cross:
                    req=planner.query(b["query"],cross,stats,cap)
                    req["sort"]={"price":"asc"}
                    routes.append((False,False,-5,0,0,i,"cross_repair",req))
            if relax and cap and sum(gaps.get(k, 0) for k in RES[:3]) >= 90:
                # Price a multi-piece repair, bounded by the remaining budget.
                cap = min(cap * 10 / 3, max(cap, (s.get("div") or 0) / 2))
            if relax and route == repair_route(dict(entry,slot=b["slot"]), stats, b["options"][""], baseline):
                route = None
            if cap and cap > 0:
                ceiling = min(cap, .35*s["div"] if s.get("div") else cap)
                for priority, kind, control in resource_routes(stats,dict(entry,slot=b["slot"]),
                                                                b["options"][""],gaps,relax):
                    limit=min(cap,5*s["div"]) if kind=="dense_repair" and s.get("div") else ceiling
                    req = planner.query(b["query"],control,stats,limit)
                    req["query"]["filters"]["trade_filters"]["filters"]["price"] = {"max":limit}
                    req["sort"] = {"price":"asc"}
                    routes.append((False,False,priority,0,0,i,kind,req))
            if route and len(route["ids"])>2 and (cap is None or cap>0):
                priority = -2 if boot_gaps and b["slot"] == "鞋子" else -0.5
                routes.append((True,False,priority,0,0,i,"repair",planner.query(b["query"],route,stats,cap)))
        for key, gap in gaps.items():
            for sid, row in stats.items():
                if not sid.startswith("explicit.") or not row.get("roll"):
                    continue
                if key in RES:
                    if not row["text"].startswith(LABELS[key] + "抗性"):
                        continue
                elif row["key"] != (key + "_stack" if key in ATTR else key):
                    continue
                roll = int(row["roll"])
                if key == "mana_regen":
                    amount = max(1,round(.55*roll))
                elif key in ("boots_ms", "accuracy"):
                    if key == "boots_ms" and b["slot"] != "鞋子":
                        continue
                    amount = round(roll * (0.86 if key == "boots_ms" else 0.6))
                else:
                    own = b["options"][""]
                    old = own.get("own", {}).get(key, own.get("global_stats", {}).get(key, 0))
                    if key == "spirit":
                        from p2f_staged_purchase import spirit
                        old = spirit(own)
                    amount = min(roll, math.ceil(max(0, old) + gap))
                if relax:
                    amount = max(1, math.ceil(amount * .55))
                route = {
                    "ids": (sid,),
                    "name": "实算补查",
                    "loose": False,
                    "sort": "",
                    "minimums": {sid: max(1, amount)},
                }
                cap = None if s["budget"] is None else (s["budget"] - spent(s)) / 10
                if cap is not None and cap <= 0:
                    continue
                if not relax and key=="mana_regen":
                    damage = sorted(((r.get("weight",0),stat,r["roll"]) for stat,r in stats.items()
                                     if stat.startswith("explicit.") and r.get("roll") and r.get("weight",0)>0
                                     and str(r.get("key","")).startswith(("flat_","inc_spell","inc_ele_atk"))),
                                    reverse=True)
                    for _,stat,amount in damage:
                        if planner.rules.fits([sid,stat],stats,planner.rules.limits(entry)):
                            route["ids"] = (sid,stat)
                            route["minimums"][stat] = max(1,round(.65*amount))
                            break
                if not relax and key == "boots_ms":
                    worn = b["options"][""]
                    speed = worn.get("ms_val") or 0
                    for line in worn.get("mods") or []:
                        found = re.search(r"移动速度提高\s*(\d+)%|(\d+)% increased Movement Speed", str(line), re.I)
                        if found:
                            speed = max(speed, int(found[1] or found[2]))
                    if speed:
                        route["minimums"][sid] = min(roll, math.ceil(speed))
                    for attr in sorted(boot_gaps, key=boot_gaps.get, reverse=True):
                        need = boot_gaps[attr] + (worn.get("own") or {}).get(attr, 0)
                        extra = next((stat for stat, r in stats.items()
                                      if stat.startswith("explicit.") and 0 < need <= (r.get("roll") or 0)
                                      and r["text"].startswith(LABELS[attr] + "抗性")
                                      and planner.rules.fits([sid, stat], stats, planner.rules.limits(entry))), None)
                        if extra:
                            route["ids"] = (sid, extra)
                            route["minimums"][extra] = math.ceil(need)
                            break
                payload = planner.query(b["query"], route, stats, cap)
                price = opportunity(b, key, s)
                if key=="mana_regen" and len(route["ids"])>1:
                    price = -1.5
                if key == "boots_ms" and len(route["ids"]) > 1:
                    price = -1
                routes.append((key != "spirit", key == "accuracy", price, -gap, -roll, i, key, payload))
                break
    return [(i, k, q) for *_, i, k, q in sorted(routes, key=lambda r: r[:-1])]


def next_feedback(s, plans, searched):
    """Use a capped PoB-guided alternative when the first cheap page has no safe win."""
    profile = s.get("profile") or {}
    gains = (profile.get("marginal") or {}).get("gains")
    # Severe elemental gaps can require multiple replacements even at high budgets.
    baseline = next(((p.get("pob") or {}).get("before") for p in plans if (p.get("pob") or {}).get("before")), {})
    gaps = deficits(baseline, baseline)
    severe = sum(gaps.get(k, 0) for k in RES[:3]) >= 90
    if gaps.get("spirit",0)>0 or severe or (any(k in gaps for k in ATTR) and s.get("budget") and s.get("div") and s["budget"]-spent(s)<=10*s["div"]):
        priority={"dense_repair","cross_repair"}
        if gaps.get("spirit",0)>0:
            priority.update(("spirit_repair","spread_repair","resource_repair","continuity_repair"))
        for i,k,q in feedback_routes(s,plans):
            if k in priority and (i,k,False) not in searched:
                return i,k,q,False
    if (s.get("budget") and s.get("div") and s["budget"] > spent(s)
            and (severe or s["budget"] - spent(s) <= 10 * s["div"])):
        attempted = {i for i, k, relaxed in searched if k == "repair" and not relaxed}
        if attempted:
            for i, k, q in feedback_routes(s, plans, relax=True):
                if i in attempted and k == "repair" and (i, k, True) not in searched:
                    return i, k, q, True
    if gains and s.get("budget") and s.get("div"):
        if any(k == "budget" for _, k, _ in searched):
            for i, k, q in feedback_routes(s, plans):
                if (i, k, False) not in searched:
                    return i, k, q, False
        import p2f_affix_pools as pools
        import p2f_search_planner as planner
        available = (s["budget"] - spent(s)) / 10
        if 0 < available <= s["div"]:
            before = next((p["pob"]["before"] for p in plans if (p.get("pob") or {}).get("before")), {})
            remaining = (before.get("metrics") or before.get("stats") or {}).get("SpiritUnreserved")
            for slot in ("胸甲", "手套", "左戒", "右戒"):
                for i, b in enumerate(s["bundles"]):
                    if (b["slot"] != slot or b["lock"] is not None or not b.get("query")
                            or (i, "budget", False) in searched or b["entry"].get("rarity") != "rare"):
                        continue
                    local = pools.for_item(profile, b["entry"], slot)
                    request = planner.budget_route(b["query"], slot, local.get("item_stats") or {},
                                                   b["options"][""], remaining,
                                                   min(available, .35 * s["div"]), gains)
                    if request:
                        return i, "budget", request, False
    for relax in (False, True):
        for i, key, query in feedback_routes(s, plans, relax=relax):
            if (i, key, relax) not in searched:
                return i, key, query, relax
    return None


def opportunity(b, key, s):
    """Lowest observed marginal cost per positive net unit; no fictitious resale credit."""
    keep = b["options"][""]

    def amount(o):
        if key == "spirit":
            from p2f_staged_purchase import spirit
            return spirit(o)
        return o.get("own", {}).get(key, o.get("global_stats", {}).get(key, 0))

    return min(
        (
            o.get("price_ex", 0) / (amount(o) - amount(keep))
            for k, o in b["options"].items()
            if k
            and k not in s["excluded"]
            and k not in s["paid"]
            and not o.get("stale_reserved")
            and amount(o) > amount(keep)
            and (s["budget"] is None or spent(s) + units(o.get("price_ex")) <= s["budget"])
        ),
        default=math.inf,
    )


def change(b, o, key):
    return o["delta"].get(
        key, o.get("global_stats", {}).get(key, 0) - b["options"][""].get("global_stats", {}).get(key, 0)
    )


def reprice(s):
    """Adjust only discretionary scores. Mandatory constraints stay in the linear model."""
    remaining = {**s.get("global_base", {}), **s["base"]}
    floors = dict(s.get("floors") or {})
    for k in RES:
        floors[k] = max(floors.get(k, 0), (s.get("chaos") or 0) if k == "chaos" else 75)
    for a in ATTR:
        floors[a] = max(
            (s.get("extra") or {}).get(a, 0) or 0, (s.get("attr_pool") or {}).get("skills", {}).get(a, 0)
        )
    for b in s["bundles"]:
        if b["lock"]:
            chosen = b["options"][b["lock"]]
            for k in floors:
                remaining[k] = remaining.get(k, 0) + change(b, chosen, k)
        if b["slot"] not in ws.SWAPS:
            for a in ATTR:
                floors[a] = max(
                    floors[a], b["options"][b["lock"] or ""].get("req", {}).get("req_" + a) or 0
                )
    for b in s["bundles"]:
        for o in b["options"].values():
            o.pop("scarcity", None)
    for key, target in floors.items():
        gap = target - remaining.get(key, 0)
        if gap <= 0:
            continue
        providers = [
            (opportunity(b, key, s), b)
            for b in s["bundles"]
            if b["lock"] is None and (b["slot"] in SLOTS or "珠宝" in b["slot"])
        ]
        available = [p for p, _ in providers if math.isfinite(p)]
        if not available:
            continue
        best = min(available)
        for price, b in providers:
            if not math.isfinite(price):
                continue
            for k, o in b["options"].items():
                if not k:
                    continue
                units_saved = min(gap, max(0, change(b, o, key)))
                unit_cost = o.get("price_ex", 0) / max(1, units_saved)
                bonus = min(3, 3 * units_saved / gap) * (1 + best) / (1 + max(price, unit_cost))
                o["scarcity"] = min(6, o.get("scarcity", 0) + bonus)


def mechanism_review(s, plan):
    """Report unproven equivalence rather than assuming a replacement grants a skill."""
    issues = []
    for b, k in zip(s["bundles"], plan["ids"]):
        old = b["options"][b["lock"] or ""]
        new = b["options"][k]

        def flag(tier, text, slot=b["slot"]):
            issues.append({"tier": tier, "slot": slot, "message": slot + text})

        def skills(item):
            return {
                m[1].strip()
                for line in (item.get("mods") or [])
                if (m := re.search(r"(?:Grants Skill|获得技能|赋予技能)[:：]\s*(.+)", str(line)))
            } | {
                f"等级 {g['level']} {g['main']}"
                for g in item.get("granted_skills") or [] if g.get("main") and g.get("level")
            }

        if b.get("core") and b["lock"] is None and (not k or new.get("is_transitional")):
            for name in sorted(skills(b["entry"]) - skills(new)):
                flag("required", f"过渡方案缺少目标技能「{name}」")
        if b["lock"] == k or (not k and not b["lock"]):
            continue
        for name in sorted(skills(old) - skills(new)):
            flag("required", f"可能失去技能「{name}」")
        if str(old.get("rarity", "")).lower() in ("unique", "暗金") and old.get("name") != new.get("name"):
            flag("unknown", "替换已有暗金，需确认专属效果")
        for label, pattern in (
            ("分裂", r"投射物.*分裂|Projectiles?.*Fork"),
            ("连锁", r"投射物.*连锁|Projectiles?.*Chain"),
            ("穿透", r"投射物.*穿透|Projectiles?.*Pierce"),
        ):
            if any(re.search(pattern, str(m), re.IGNORECASE) for m in old.get("mods") or []) and not any(
                re.search(pattern, str(m), re.IGNORECASE) for m in new.get("mods") or []
            ):
                flag("coverage", f"可能失去投射物{label}，单体 DPS 不能衡量清图影响")
        for cn, en in (("生命", "Life"), ("魔力", "Mana")):

            def leech(item, cn=cn, en=en):
                return any(
                    re.search(
                        rf"转化为{cn}偷取|Leech .* Physical (?:Attack )?Damage as {en}|(?:Physical )?(?:Attack )?Damage Leeched as {en}",
                        str(m),
                        re.IGNORECASE,
                    )
                    for m in (item.get("mods") or [])
                )

            if leech(old) and not leech(new):
                flag("utility", f"失去{cn}偷取")
    return issues


def mechanisms(s, plan):
    return [r["message"] for r in mechanism_review(s, plan) if r["tier"] != "coverage"]


def apply_reservation(xml, choice):
    """Only replay the exact socket groups that were reviewed."""
    from xml.etree import ElementTree as ET
    from p2f_expert_pob import selected

    if choice.get("transition"):
        from p2f_entry_transition import apply
        return apply(xml, choice["transition"], choice["level"], choice.get("protected", ()))
    root = ET.fromstring(xml)
    primary, names = evidence.selected_skills(xml)
    groups = choice.get("groups") or [choice["group"]]
    for i, label in zip(groups, choice["skill"].split("、"), strict=True):
        group = selected(root, i)
        gem = group.find("Gem")
        if (not primary or not names or i == primary or label.casefold() in names or
                group.get("source") or group.get("p2fGrantedBy") or group.get("includeInFullDPS") == "true" or
                gem is None or gem.get("nameSpec") != label or group.get("enabled") == "false"):
            raise ValueError("技能组已变化，请重新复核精魂")
        group.set("enabled", "false")
    return ET.tostring(root, encoding="unicode")


def spirit_review(xml, limit=8, *, allow_surplus=False):
    """Counterfactuals only. Never silently deactivate a reservation."""
    from xml.etree import ElementTree as ET

    from p2f_expert_pob import selected

    index, names = evidence.selected_skills(xml)
    if not index or not names:
        return []
    root = ET.fromstring(xml)
    scenes = [{"id": "base", "xml": xml}]
    labels = {}
    for i in range(1, len(root.findall(".//Skill")) + 1):
        if i == index:
            continue
        try:
            group = selected(root, i)
        except ValueError:
            continue
        if group.get("source") or group.get("p2fGrantedBy") or group.get("includeInFullDPS") == "true":
            continue
        gem = group.find("Gem")
        if gem is None or not gem.get("nameSpec") or gem.get("enabled") == "false":
            continue
        label = gem.get("nameSpec")
        if label.casefold() in names or any(
            child.get("enabled") != "false" and "Support" not in child.get("skillId", "")
            and "SupportGem" not in child.get("gemId", "") for child in group.findall("Gem")[1:]
        ):
            continue
        previous = group.get("enabled")
        group.set("enabled", "false")
        scenes.append({"id": str(i), "xml": ET.tostring(root, encoding="unicode")})
        labels[str(i)] = label
        if previous is None:
            group.attrib.pop("enabled")
        else:
            group.set("enabled", previous)
        if len(labels) >= limit:
            break
    if not labels:
        return []
    result = evidence.batch(xml, scenes, timeout_sec=15)
    if not result.get("ok"):
        return []
    rows = result["batch"]
    base = rows.get("base", {})
    before = base.get("stats", {}).get("SpiritUnreserved")
    if before is None or (before >= 0 and not allow_surplus) or base.get("unverified_skill"):
        return []
    suggestions = []
    for k, label in labels.items():
        row = rows.get(k, {})
        remaining = row.get("stats", {}).get("SpiritUnreserved")
        delta = evidence.gain(base, row)
        if (
            remaining is None
            or remaining <= before
            or not delta
            or min(delta) < 0
            or row.get("unverified_skill")
            or any(not issue.startswith("剩余精魂") for issue in evidence.tradeoffs(base, row))
        ):
            continue
        suggestions.append(
            {"skill": label, "group": int(k), "released": remaining - before, "remaining": remaining}
        )
    suggestions.sort(key=lambda x: -x["released"])
    if len(suggestions) >= 2 and suggestions[0]["remaining"] < 0:
        from itertools import combinations

        choices = {}
        for size in (2, 3):
            for subset in combinations(suggestions[:4], size):
                if sum(r["released"] for r in subset) + before < 0:
                    continue
                key = str(len(choices))
                trial = ET.fromstring(xml)
                for r in subset:
                    selected(trial, r["group"]).set("enabled", "false")
                choices[key] = (subset, ET.tostring(trial, encoding="unicode"))
                if len(choices) >= 4:
                    break
            if choices:
                break
        if choices:
            result = evidence.batch(
                xml, [{"id": k, "xml": v[1]} for k, v in choices.items()], timeout_sec=12
            )
            for k, row in (result.get("batch", {}) if result.get("ok") else {}).items():
                if k not in choices:
                    continue
                delta = evidence.gain(base, row)
                remaining = row.get("stats", {}).get("SpiritUnreserved")
                if (
                    remaining is None
                    or remaining < 0
                    or not delta
                    or min(delta) < 0
                    or row.get("unverified_skill")
                    or evidence.tradeoffs(base, row)
                ):
                    continue
                subset = choices[k][0]
                suggestions.insert(
                    0,
                    {
                        "skill": "、".join(r["skill"] for r in subset),
                        "groups": [r["group"] for r in subset],
                        "released": remaining - before,
                        "remaining": remaining,
                    },
                )
    # Prefer the fewest changes and the smallest sufficient release.
    suggestions.sort(key=lambda r: (r["remaining"] < 0, len(r.get("groups", [0])), abs(r["remaining"])))
    return suggestions[:3]


def premium_continuity(entry,stats,worn):
    """Require dual flat damage or life, plus a scarce function of the worn piece."""
    import p2f_affix_rules as rules
    slot=entry["slot"]
    mods=" ".join(map(str,worn.get("mods",())))
    chosen={}
    def add(test,minimum):
        for sid,r in stats.items():
            if (sid.startswith("explicit.") and test(r) and r.get("roll") and
                    rules.fits([*chosen,sid],stats,rules.limits(entry))):
                chosen[sid]=min(minimum,int(r["roll"]))
                return True
        return False
    def axis(k,minimum):
        return add(lambda r:r.get("key")==k,minimum)
    if slot in ("手套","左戒","右戒"):
        for cn,en in (("魔力","Mana"),("生命","Life")):
            if re.search(rf"转化为{cn}偷取|Damage Leeched as {en}",mods,re.I):
                if not add(lambda r:"转化为"+cn+"偷取" in r.get("text",""),1):
                    return
        types=[key for key,cn,en in (("flat_phys","物理","Physical"),("flat_fire","火焰","Fire"),
                                      ("flat_light","闪电","Lightning"),("flat_cold","冰霜","Cold"))
               if re.search(rf"攻击附加[^，]*{cn}|Adds [0-9 .]+to [0-9 .]+{en} Damage to Attacks",mods,re.I)]
        if len(types)<2 or not all(axis(t,15 if t=="flat_phys" else 20) for t in types[:2]):
            return
        if len(chosen)==2:
            axis("life",75)
    elif slot in ("鞋子","腰带","胸甲"):
        if slot=="鞋子" and not axis("boots_ms",30):
            return
        if not axis("life",100 if slot!="胸甲" else 150):
            return
        for k,en in zip(RES[:3],("Fire","Cold","Lightning")):
            if en+" Resistance" in mods or LABELS[k]+"抗性" in mods:
                add(lambda r:r.get("text","").startswith(LABELS[k]+"抗性"),30)
        if len(chosen)<2:
            return
    else:
        return
    return dict(ids=tuple(chosen),minimums=chosen,sort="",name="高预算保留功能",loose=False)


def premium_query(template, low, high):
    """Quote one divine band without mutating the original filter or its sort."""
    from copy import deepcopy
    payload=deepcopy(template)
    trade=payload["query"].setdefault("filters",{}).setdefault("trade_filters",{})
    trade["disabled"]=False
    trade.setdefault("filters",{})["price"]=dict(option="divine",min=round(low+.01,2),
                                                max=math.floor(high*100)/100)
    return payload


def upper_band(s):
    """Fill missing expensive bands for the active scope, preserving identity and roll filters."""
    div = s.get("div") or 0
    if not div or not s.get("budget"):
        return
    available = (s["budget"] - spent(s)) / (10 * div)
    if available < 100 or s.get("goal") == "cost":
        return
    import p2f_premium as premium
    caster=premium.caster_setup([dict(x["entry"],slot=x["slot"]) for x in s["bundles"]])
    candidates = []
    for i, b in enumerate(s["bundles"]):
        entry = b["entry"]
        if b["lock"] is not None or entry.get("weapon") or entry.get("swap_role") or b["slot"] in ws.SWAPS:
            continue
        query = (b.get("query") or {}).get("query") or {}
        if not query or not (
            query.get("name") or query.get("type") or query.get("filters", {}).get("type_filters")
        ):
            continue
        named = str(entry.get("rarity", "")).lower() in ("unique", "暗金")
        if named and not query.get("name"):
            continue
        if not named and b["slot"] not in ("主手武器", *SLOTS):
            continue
        if not named and (s.get("profile") or {}).get("affix_pools"):
            import p2f_affix_pools as pools
            import p2f_search_planner as planner
            local=pools.for_item(s["profile"],entry,b["slot"])
            stats=local.get("item_stats",{})
            focused=premium.upgrade_query(b["query"],dict(entry,slot=b["slot"]),local,caster)
            if focused:
                # Price a potential centrepiece even on a short first pass.
                # Supporting slots keep a complementary half-budget search.
                primary=b["slot"] in ("胸甲","项链","手套","左戒")
                bands=((.5,1),(.25,.5)) if primary else ((.25,.5),(.5,1))
                for n,(lo,hi) in enumerate(bands):
                    candidates.append(((True,0,n,-2 if primary else 0,i),i,premium_query(focused,lo*available,hi*available)))
            route=premium_continuity(dict(entry,slot=b["slot"]),stats,b["options"].get("",{}))
            if route:
                req=planner.query(b["query"],route,stats,available*div)
                req["sort"]={"price":"asc"}
                # Preserve mandatory filters. Count groups are soft BD search hints.
                mandatory=[g for g in query.get("stats",[]) if g.get("type") in ("and","not")]
                req["query"]["stats"].extend(mandatory)
                for band,(lo,hi) in enumerate(((.05,.5),(.5,1))):
                    candidates.append(((True,0,band,-1,i),i,premium_query(req,lo*available,hi*available)))
        prices = [
            o.get("price_ex", 0) / div
            for k, o in b["options"].items()
            if k
            and k not in s["excluded"]
            and k not in s["paid"]
            and not o.get("owned_location")
            and not o.get("is_transitional")
            and not o.get("stale_reserved")
        ]
        # Named items keep their original two bands. For rares distinguish a
        # centrepiece from a pair of mid-priced upgrades and support pieces.
        bands = ((.5,1),(.15,.5)) if named else ((.5,.75),(.25,.5),(.75,1),(.1,.25),(.05,.1))
        for band, (low, high) in enumerate(bands):
            count=sum(low * available < v <= high * available for v in prices)
            if count >= (1 if named else 3):
                continue
            payload = premium_query(b["query"],low*available,high*available)
            q = payload["query"]
            if named and entry.get("base_type"):
                q["type"] = entry["base_type"]
            priority = (not named, count, band, b["slot"] not in ("主手武器","项链"), i)
            candidates.append((priority, i, payload))
    effort=depth.budget(s.get("profile"))
    seen=set()
    # Allocate one request per eligible slot before the next band. Named
    # uniques keep priority. Do not spend the full quota on one rich slot.
    counts={}
    ordered=[]
    for priority,i,payload in sorted(candidates,key=lambda v:v[0]):
        key=(i,repr(payload))
        if key in seen:
            continue
        seen.add(key)
        turn=counts.get(i,0)
        counts[i]=turn+1
        ordered.append(((priority[0],turn,*priority[1:]),i,payload))
    for _,i,payload in sorted(ordered,key=lambda v:v[0])[:effort.probes*3]:
        yield i,payload


def dense_routes(stats, entry, gaps):
    """Price a complete suffix set when the remaining slots must carry large deficits."""
    import p2f_affix_rules as rules
    slot=entry["slot"]
    deficit=sum(max(0,gaps.get(k,0)) for k in RES[:3])
    if slot not in SLOTS or deficit<90 or (deficit<140 and not any(
            gaps.get(k,0)>0 for k in (*ATTR,"spirit"))):
        return
    axes=sorted((k for k in RES[:3] if gaps.get(k,0)>0),key=lambda k:-gaps[k])
    attr=max(ATTR,key=lambda k:gaps.get(k,0))
    seen=set()
    for with_attr in (True,False):
        selected={}
        def add(test,floor):
            for sid,row in stats.items():
                if (sid.startswith("explicit.") and row.get("roll") and test(row)
                        and rules.fits([*selected,sid],stats,rules.limits(entry))):
                    selected[sid]=min(floor,int(row["roll"]))
                    return True
            return False
        if with_attr and (gaps.get(attr,0)<10 or not add(lambda r:r.get("key")==attr+"_stack",min(26,gaps[attr]))):
            continue
        for key in axes:
            if len(selected)==3:
                break
            add(lambda r:r.get("text","").startswith(LABELS[key]+"抗性"),32)
        if len(selected)==2 and gaps.get("spirit",0)>0:
            add(lambda r:r.get("key")=="life",90)
        if len(selected)<3 or tuple(selected) in seen:
            continue
        seen.add(tuple(selected))
        if slot=="鞋子":
            add(lambda r:r.get("key")=="boots_ms",30)
        yield dict(ids=tuple(selected),minimums=selected,name="高缺口属性与多抗",sort="",loose=False)


def resource_routes(stats, entry, worn, gaps, relax=False):
    if not relax:
        for route in dense_routes(stats,entry,gaps):
            yield -2.6,"dense_repair",route
    if entry["slot"] in ("胸甲","项链") and gaps.get("spirit",0)>0:
        if route := spirit_route(stats,worn,gaps,relax):
            yield -3,"spirit_repair",route
    if not relax and sum(gaps.get(k,0) for k in RES[:3])>=90:
        if route := continuity_route(stats,entry,worn,gaps):
            yield -2.5,"continuity_repair",route
        if route := recovery_route(stats,entry,worn,gaps):
            yield -2.4,"resource_repair",route
        if route := spread_route(stats,entry,gaps):
            yield -2,"spread_repair",route


def recovery_route(stats, entry, worn, gaps):
    """Try a complementary prefix when direct spirit or mana repairs cost damage."""
    import p2f_affix_rules as rules
    caps=rules.limits(entry)
    slot=entry["slot"]
    selected={}
    def add(key,amount):
        for sid,r in stats.items():
            if not sid.startswith("explicit.") or not r.get("roll"):
                continue
            if key in RES:
                if not r.get("text","").startswith(LABELS[key]+"抗性"):
                    continue
            elif r.get("key")!=key:
                continue
            if rules.fits([*selected,sid],stats,caps):
                selected[sid]=min(int(r["roll"]),amount)
                return True
        return False
    if slot=="项链":
        mods=" ".join(worn.get("mods") or [])
        match=re.search(r"近战技能等级\s*\+(\d+)|\+(\d+) to Level of all Melee Skills",mods,re.I)
        if not match or not gaps.get("spirit") or not add("plus_melee_lv",int(match[1] or match[2])):
            return None
        if not add("spirit",max(1,min(24,math.ceil(gaps["spirit"]*.3)))):
            return None
    elif gaps.get("mana_regen") and slot in ("头盔","左戒","右戒"):
        if not add("mana",80):
            return None
        if slot!="头盔":
            add("mana_regen",45)
        for axis in sorted(RES[:3],key=lambda k:-gaps.get(k,0)):
            if gaps.get(axis,0)>0:
                add(axis,27)
            if len(selected)>=4:
                break
    if len(selected)>=2:
        return dict(ids=tuple(selected),minimums=selected,name="保留输出并恢复资源",sort="",loose=False)


def continuity_route(stats, entry, worn, gaps):
    """Preserve leech or skill levels when moving a large spirit deficit across pieces."""
    import p2f_affix_rules as rules
    slot=entry["slot"]
    if slot not in ("左戒","右戒","项链","手套") or (slot=="项链" and not gaps.get("spirit")):
        return None
    selected = {}
    caps = rules.limits(entry)
    def add(key, amount, text=None):
        for sid,r in stats.items():
            if not sid.startswith("explicit.") or not rules.fits([*selected,sid],stats,caps):
                continue
            if (text and text in r.get("text","")) or (key and r.get("key")==key):
                selected[sid] = max(1,min(int(r.get("roll") or amount),amount))
                return True
        return False
    mods = " ".join(worn.get("mods") or [])
    if slot=="项链":
        match = re.search(r"近战技能等级\s*\+(\d+)|\+(\d+) to Level of all Melee Skills",mods,re.I)
        if not match or not add("plus_melee_lv",int(match[1] or match[2])):
            return None
        if not add("spirit", min(35,math.ceil(gaps["spirit"]/2))):
            return None
    else:
        for cn,en in (("魔力","Mana"),("生命","Life")):
            if re.search(rf"转化为{cn}偷取|Damage Leeched as {en}|Leech .* Physical (?:Attack )?Damage as {en}",mods,re.I):
                if not add(None,1,"转化为"+cn+"偷取"):
                    return None
        if not selected:
            return None
    for key in sorted(RES[:3],key=lambda k:-gaps.get(k,0)):
        if gaps.get(key,0)>0:
            add(None,min(25,gaps[key]),LABELS[key]+"抗性")
        if len(selected)>=3:
            break
    if len(selected)>=2:
        return dict(ids=tuple(selected),minimums=selected,name="保留技能或偷取并补缺",sort="",loose=False)


def spread_route(stats, entry, gaps):
    """Price two complementary resistances without consuming the damage slot."""
    import p2f_affix_rules as rules
    slot = entry["slot"]
    if slot not in ("头盔","腰带","左戒","右戒","手套","鞋子"):
        return None
    caps = rules.limits(entry)
    selected = {}
    for key in sorted(RES[:3],key=lambda k:-gaps.get(k,0)):
        if gaps.get(key,0)<=0:
            continue
        for sid,r in stats.items():
            if (sid.startswith("explicit.") and r.get("text","").startswith(LABELS[key]+"抗性")
                    and r.get("roll") and rules.fits([*selected,sid],stats,caps)):
                selected[sid] = min(int(r["roll"]),max(25,min(35,math.ceil(gaps[key]/2))))
                break
        if len(selected)==2:
            break
    if len(selected)<2:
        return None
    extra, floor = ("boots_ms",20) if slot=="鞋子" else (
        ("mana_regen",30) if slot in ("左戒","右戒") else ("life",60))
    for sid,r in stats.items():
        if (sid.startswith("explicit.") and r.get("key")==extra and r.get("roll")
                and rules.fits([*selected,sid],stats,caps)):
            selected[sid] = min(int(r["roll"]),floor)
            break
    return dict(ids=tuple(selected),minimums=selected,name="跨部位双抗补缺",sort="",loose=False)


def spirit_route(stats, worn, gaps, relax=False):
    """Find cheap reservation repairs without requiring every BD damage suffix."""
    from p2f_staged_purchase import spirit
    required = spirit(worn) + gaps.get("spirit", 0)
    if required <= 0:
        return None
    selected = {}
    for sid, row in stats.items():
        if sid.startswith("explicit.") and row.get("key") == "spirit" and row.get("roll"):
            selected[sid] = min(int(row["roll"]), max(1, math.ceil(required*(.6 if relax else 1))))
            break
    if not selected:
        return None
    if not relax:
        key = max(RES[:3],key=lambda k:gaps.get(k,0))
        if gaps.get(key,0)>0:
            for sid,row in stats.items():
                if sid.startswith("explicit.") and row.get("text","").startswith(LABELS[key]+"抗性") and row.get("roll"):
                    share = .5 if sum(gaps.get(k,0) for k in RES[:3])>=90 else 1
                    selected[sid] = min(int(row["roll"]), max(15, math.ceil(gaps[key]*share)))
                    break
    return dict(ids=tuple(selected), minimums=selected, name="精魂补缺", sort="", loose=False)


def repair_route(entry, stats, worn, before, *, relax=False, economy=False):
    """Replace the removed item's contribution plus outstanding deficits, within affix limits."""
    import p2f_affix_rules as rules

    if str(entry.get("rarity", "rare")).lower() != "rare" or entry.get("swap_role") or entry.get("weapon"):
        return None
    own = worn.get("own") or {}
    gaps = deficits(before, before)
    if not any(k in gaps for k in (*RES[:3], *ATTR, "spirit")):
        return None
    totals = before.get("resTotal") or []
    axes = []
    for index, key in enumerate(RES):
        value = own.get(key, 0)
        if index < 3 and index < len(totals) and totals[index] is not None:
            value += 75 - totals[index]
        else:
            value += gaps.get(key, 0)
        if value > 0:
            axes.append((key, math.ceil(value)))
    axes.sort(key=lambda row: (row[0] not in gaps, -row[1]))
    from p2f_staged_purchase import spirit

    # If one piece cannot cover the deficit, price complementary suffixes.
    # This affects search only. Final PoB and per-build requirements stay unchanged.
    spread = economy and sum(gaps.get(k, 0) for k in RES[:3]) >= 90
    if spread:
        axes = [(key, min(32, max(25, math.ceil(need / 2)))) for key, need in axes if key != "chaos"]
        if own.get("chaos", 0) > 0:
            axes.insert(0, ("chaos", max(own["chaos"], 12)))
    required = spirit(worn) + gaps.get("spirit", 0)
    if spread:
        required = max(spirit(worn), min(35, required))
    if required > 0:
        axes.insert(0, ("spirit", required))
    if entry["slot"] == "鞋子":
        speed = worn.get("ms_val") or 0
        for line in worn.get("mods") or ():
            m = re.search(r"移动速度提高\s*(\d+)%|(\d+)% increased Movement Speed", str(line), re.I)
            if m:
                speed = max(speed, int(m[1] or m[2]))
        if speed:
            axes.insert(0, ("boots_ms", speed))
    for key in ATTR:
        if key in gaps:
            axes.append((key, own.get(key, 0) + gaps[key]))
    if not relax and not economy:
        axes.append(("life", 90))
    selected = {}
    caps = rules.limits(entry)
    # Preserve sustain before spending all suffixes on elemental resistances.
    if entry["slot"] in ("左戒", "右戒") and economy:
        for cn, en in (("魔力", "Mana"), ("生命", "Life")):
            pattern = rf"转化为{cn}偷取|Leech .* Physical (?:Attack )?Damage as {en}|Damage Leeched as {en}"
            if not any(re.search(pattern, str(m), re.I) for m in worn.get("mods") or []):
                continue
            sid = next((i for i,r in stats.items() if i.startswith("explicit.")
                        and r["text"].startswith("物理攻击伤害的") and r["text"].endswith(cn + "偷取")), None)
            if not sid or not rules.fits([*selected, sid], stats, caps):
                return None
            selected[sid] = 1
        if selected and spread:
            for mod in worn.get("mods") or []:
                hit = re.search(r"攻击附加\s*(\d+)\s*[-–]\s*(\d+)\s*物理伤害", str(mod))
                if hit:
                    axes.insert(0, ("flat_phys", (int(hit[1]) + int(hit[2])) / 2))
                    break
    for key, need in axes:
        for sid, row in stats.items():
            if not sid.startswith("explicit.") or not row.get("roll"):
                continue
            if key in RES:
                if not row["text"].startswith(LABELS[key] + "抗性"):
                    continue
            elif row.get("key") != (key + "_stack" if key in ATTR else key):
                continue
            if not rules.fits([*selected, sid], stats, caps):
                continue
            selected[sid] = max(
                1, min(int(row["roll"]), math.ceil(need * (0.7 if relax and key != "boots_ms" else 1)))
            )
            break
        if len(selected) >= (3 if relax else 5):
            break
    if len(selected) >= 2:
        return dict(ids=tuple(selected), minimums=selected, name="保留现穿贡献并补缺", sort="", loose=False)
