"""Finite pool integer model for gear, purchases, attribute points and socketables."""

from __future__ import annotations

import sys
import re
from collections import defaultdict
from pathlib import Path

import p2f_weapon_sets as ws
import p2f_swap_roles as roles
import p2f_purchase_preferences as prefs
import p2f_global_needs as needs
import p2f_weapon_market as weapons

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / ".purchase_lib"))
import pulp as lp

ATTR = ("str", "dex", "int")
RES = ("fire", "cold", "light", "chaos")
RUNE = (
    ("fire", "fire_rune", "沙漠符文", 14, "Fire"),
    ("cold", "cold_rune", "冰川符文", 14, "Cold"),
    ("light", "light_rune", "风暴符文", 14, "Lightning"),
    ("fire", "perf_fire_rune", "完美沙漠符文", 22, "Fire"),
    ("cold", "perf_cold_rune", "完美冰川符文", 22, "Cold"),
    ("light", "perf_light_rune", "完美风暴符文", 22, "Lightning"),
    ("chaos", "chaos_core", "塔卡提的灵核", 13, "Chaos"),
)


def units(value):
    return round(float(value or 0) * 10)


def rune_choices(slot, item, rates):
    """Match every removable resistance rune to its exact effect, including merged lines."""
    if slot not in ("头盔", "胸甲", "手套", "鞋子", "副手") or item.get("mirrored"):
        return []
    import p2f_augments
    if p2f_augments.jewel_only(item):
        return []
    names = item.get("socketed_items") or []
    count = item.get("sockets")
    if isinstance(count, list):
        count = len(count)
    if not names or not isinstance(count, int) or count < len(names) or not all(isinstance(n, str) for n in names):
        return []
    mods = item.get("mods") or []
    lines = item.get("rune_mods") or [m for m in mods if m.startswith("[符文]")]
    if not lines or any(line not in mods for line in lines):
        return []
    lookup = {name:(key, amount, en, rates.get(code)) for key,code,name,amount,en in RUNE}
    for k, name, en in (("fire","沙漠","Fire"), ("cold","冰川","Cold"), ("light","风暴","Lightning")):
        for tier, amount in (("高级",18), ("次级",10)):
            lookup[tier + name + "符文"] = (k, amount, en, None)
    totals = defaultdict(int)
    for line in lines:
        match = re.fullmatch(r"(火焰|冰霜|闪电|混沌)抗性\s*\+(\d+)%", line.removeprefix("[符文]").strip())
        if not match:
            return []
        totals[dict(火焰="fire",冰霜="cold",闪电="light",混沌="chaos")[match[1]]] += int(match[2])
    choices = []
    for name in names:
        if name not in lookup:
            return []
        stat, amount, en, price = lookup[name]
        totals[stat] -= amount
        choices.append(dict(old=name, stat=stat, amount=amount, en=en,
                            loss=units(price), loss_unknown=not price))
    return choices if not any(totals.values()) else []


def replacements(o):
    return o.get("rune_choices", [o["replaceable"]] if o.get("replaceable") else [])


def spent(s):
    return s["prior"] + sum(s["paid"].values()) + sum(x["cost"] for x in s["retired"])


def estimate(s, b, old):
    """A low quantile of comparable listings, never a credit to cash."""
    if not old:
        return None
    o = b["options"][old]
    base = o.get("live_base_type")
    if not base:
        return None
    samples = [
        (v["price_ex"], key)
        for key, v in b["options"].items()
        if key
        and not v.get("owned_location")
        and key != old
        and key not in s["excluded"]
        and key not in s["paid"]
        and v.get("live_base_type") == base
        and v.get("corrupted") == o.get("corrupted")
        and abs(v["quality"] - o["quality"]) <= 8
    ]
    if len(samples) < 4:
        return None
    # Match P2V's ordinary listing estimator even on standalone installations.
    prices = sorted(float(price) for price, _ in samples)
    n = len(prices)
    if n >= 5:
        prices = prices[n // 10 : n - n // 5]
    return units(round(prices[(len(prices) - 1) * 3 // 10], 1))


def jewel_slot(slot):
    return "珠宝" in slot or "jewel" in slot.lower()


def option_score(s, bundle, option, goal):
    entry = bundle.get("entry", {})
    if entry.get("swap_role"):
        return roles.score(entry["swap_role"], option, s)
    import p2f_item_value
    raw = weapons.score(option, entry.get("weapon"), goal)
    return p2f_item_value.score(option, raw, goal) + option.get("scarcity", 0)


def impossible(s, allow_shortfall):
    """Relax cross-slot conflicts, prices and local requirements for a cheap upper bound."""
    if s.get("_augments"):
        return False
    stats = dict(s["base"])
    holes = 0
    cash = None if s.get("budget") is None else s["budget"] - spent(s)
    for b in s["bundles"]:
        if b["lock"] is not None:
            choices = [b["options"][b["lock"]]]
        else:
            choices = [o for k,o in b["options"].items() if not k or (
                not o.get("stale_reserved") and k not in s.get("excluded", ())
                and k not in s.get("paid", {}) and (cash is None or units(o.get("price_ex",0)) <= cash)
                and (not s.get("level") or (o.get("req",{}).get("req_level") or 0) <= s["level"]))]
        if not choices:
            return True
        holes += max(o["holes"] + len(replacements(o)) for o in choices)
        for k in ATTR + RES[:3]:
            stats[k] += max(o["delta"].get(k, 0) for o in choices)
    if not allow_shortfall and not s.get("jewels_only"):
        if sum(max(0, 75 - stats[k]) for k in RES[:3]) > holes * 22 + 1e-6:
            return True
    if not s.get("adaptive"):
        need = sum(int(s["extra"].get(k) or 0) for k in ATTR)
        if sum(stats[k] for k in ATTR) + s["flex"] * 5 < need - 1e-6:
            return True
        if not s.get("attr_pool") and any(
            stats[k] + s["flex"] * 5 < int(s["extra"].get(k) or 0) - 1e-6 for k in ATTR
        ):
            return True
    return False


def _solve_model(model, seconds):
    """Reuse only identical CBC problems within the active purchase calculation."""
    import hashlib
    context=getattr(sys.modules.get("p2f_pob_calc"),"_session",None)
    session=context.get() if context else None
    if session is None:
        return model.solve(lp.PULP_CBC_CMD(msg=False,timeLimit=seconds,threads=0))
    variables=model.variables()
    def coeffs(expr):
        return (expr.constant,tuple((v.name,n) for v,n in expr.items()))
    spec=(model.sense,tuple((v.name,v.lowBound,v.upBound,v.cat) for v in variables),
          coeffs(model.objective),tuple((c.sense,coeffs(c)) for c in model.constraints.values()))
    key=hashlib.sha256(repr(spec).encode()).digest()
    cache=session.solved_models
    if key in cache:
        solution=cache[key]
        if solution is None:
            return lp.LpStatusInfeasible
        for v,value in zip(variables,solution,strict=True):
            v.varValue=value
        model.assignStatus(lp.LpStatusOptimal,lp.LpSolutionOptimal)
        return lp.LpStatusOptimal
    status=model.solve(lp.PULP_CBC_CMD(msg=False,timeLimit=seconds,threads=0))
    if len(cache)<1024:
        if status==lp.LpStatusInfeasible:
            cache[key]=None
        elif status==lp.LpStatusOptimal and model.sol_status==lp.LpSolutionOptimal:
            cache[key]=tuple(v.varValue for v in variables)
    return status


def solve(s, rescue=False, allow_shortfall=False):
    """None means proven infeasible. Never treat a timeout as proof of infeasibility."""
    if not rescue and impossible(s, allow_shortfall):
        return None
    economy = s.get("_economy", False)
    measured_axes = ([], [])
    mana_changes = []
    available_cash = None if rescue or s["budget"] is None else s["budget"] - spent(s)
    model = lp.LpProblem("purchase", lp.LpMinimize)
    choices, locks, prices, free, losses, scores = {}, {}, [], [], [], []
    preferences = s.get("preferences", [])
    hits = [[] for _ in preferences]
    goal = s.get("goal", "balanced")
    protected = "defense_score" if goal == "offense" else "offense_score"
    protection = []
    same_id = defaultdict(list)
    deferred = {}
    enhanced = bool(s.get("_augments"))
    stats = {k: lp.LpAffineExpression(constant=s["base"][k]) for k in ATTR + RES}
    holes, swaps = [], {}
    for i, b in enumerate(s["bundles"]):
        old = b["lock"]
        role = b.get("entry", {}).get("swap_role")
        available = {}
        forced = s.get("_forced", {}).get(i)
        for key, o in b["options"].items():
            # A search constraint must not grant paid/owned privileges to a listing.
            if forced is not None and key != forced:
                continue
            if b["slot"] == "项链" and "oil_amulets" in s and key not in s["oil_amulets"]:
                continue
            spec = b.get("entry", {}).get("weapon")
            if spec and not weapons.eligible(o, spec):
                continue
            if o.get("stale_reserved"):
                continue
            if old is not None and old != key and not rescue:
                continue
            if (key and available_cash is not None and key not in s["paid"]
                    and units(o.get("price_ex")) > available_cash):
                continue
            if key and (key in s["excluded"] or (key in s["paid"] and key != old)):
                continue
            if not key and b["required"] and not (old is None and jewel_slot(b["slot"])):
                continue
            if key and s["level"] and o["req"].get("req_level", 0) > s["level"]:
                continue
            matched = [j for j, row in enumerate(preferences)
                       if prefs.applies(row, b["slot"]) and prefs.matches(row, o)]
            if (key and key != old and o.get("random_verified") is False and not matched
                    and not s.get("floors") and not b["required"]):
                continue
            if role and key and key != old and not roles.eligible(role, o):
                continue
            # Spare weapons have no demonstrated contribution to active-set DPS.
            if (b["slot"] in ws.SWAPS and key and key != old and not b["required"]
                    and not role and not spec and not matched):
                continue
            x = lp.LpVariable(f"x{i}_{len(available)}", cat="Binary")
            for j in matched:
                hits[j].append(x)
            available[key] = x
            if key:
                same_id[key].append(x)
                if key not in s["paid"]:
                    prices.append(units(o["price_ex"]) * x)
            holes.append(o["holes"] * x)
            free.append(o.get("free", o["holes"]) * x)
            for position, old_rune in enumerate([] if enhanced else replacements(o)):
                y = lp.LpVariable(f"replace_{len(swaps)}", cat="Binary")
                model += y <= x
                swaps[i, key, position] = (y, old_rune)
                stats[old_rune["stat"]] -= old_rune["amount"] * y
            for k, amount in o["delta"].items():
                stats[k] += amount * x
            score = option_score(s, b, o, goal)
            if economy:
                trial = (o.get("fit") or {}).get("trial")
                if not key:
                    score = 0
                elif trial:
                    d, e = trial["dps"], trial["ehp"]
                    if old is None:
                        measured_axes[0].append(round(100 * d) * x)
                        measured_axes[1].append(round(100 * e) * x)
                        if s.get("_sustain_control"):
                            mana_changes.append(round(100 * (o["fit"].get("mana_delta") or 0)) * x)
                    weight = {"offense": .8, "defense": .2}.get(goal, .5)
                    score = weight * d + (1-weight) * e + min(0, d, e) - .25
                else:
                    score = -1
            scores.append(round(score * 10) * x)
            if goal in ("offense", "defense") and key and b["slot"] not in ws.SWAPS:
                worn = b["options"][""]
                if protected in worn and protected in o and worn.get("name") != "空位":
                    protection.append(round((o[protected] - worn[protected]) * 10) * x)
        if not available:
            return None
        if b["required"] and old is None and "" in available:
            deferred[i] = available[""]
        choices[i] = available
        model += lp.lpSum(available.values()) == 1
        if rescue and old is not None:
            resale = estimate(s, b, old)
            paid = s["paid"].get(old, 0)
            loss = max(0, paid - (resale or 0))
            changed = 1 - available.get(old, 0)
            losses.append(loss * changed)
            locks[i] = (changed, resale, loss)
    # Free keeps and unfilled sockets are valid even when the market has no listings.
    if not choices:
        return None
    for ids in s.get("_rejected", []):
        model += lp.lpSum(choices[i].get(k, 0) for i, k in enumerate(ids)) <= len(ids) - 1
    for group in same_id.values():
        if len(group) > 1:
            model += lp.lpSum(group) <= 1

    finishes = []
    for op in s.get("_finishes", []):
        x = choices[op["index"]].get(op["key"])
        if x is None:
            continue
        y = lp.LpVariable(f"finish_{len(finishes)}", cat="Binary")
        model += y <= x
        prices.append(op["cost"] * y)
        scores.append(op["score"] * y)
        finishes.append((y, op))
    aug_vars, aug_attrs = [], {}
    if enhanced:
        import p2f_augments

        aug_vars, aug_attrs = p2f_augments.joint(model, s, choices, stats, scores, prices, lp)

    points = {a: lp.LpVariable("point_" + a, 0, s["flex"], cat="Integer") for a in ATTR}
    model += lp.lpSum(points.values()) <= s["flex"]
    for a in ATTR:
        stats[a] += 5 * points[a]

    # Remove the active pair before checking the other weapon groups. A weapon cannot
    # use its own bonuses to qualify, but its paired item may contribute.
    import p2f_purchase_attributes as attributes
    transfers = attributes.joint(s, model, lp, stats, scores)
    shared = {a: stats[a].copy() for a in ATTR}
    pairs = {slot: {a: lp.LpAffineExpression() for a in ATTR} for slot in ws.SWAPS}
    for i, available in choices.items():
        b = s["bundles"][i]
        slot = b["slot"]
        for a in ATTR:
            if slot in ("主手武器", "副手"):
                shared[a] -= aug_attrs.get(slot, {}).get(a, 0)
                shared[a] -= lp.lpSum(x * b["options"][key]["own"][a] for key, x in available.items())
            elif slot in pairs:
                pairs[slot][a] += lp.lpSum(x * b["options"][key]["own"][a] for key, x in available.items())

    if s.get("_measured_pair"):
        weapon_set, floors = s["_measured_pair"]
        left, right = ws.HANDS[weapon_set]
        for a in ATTR:
            model += shared[a] + pairs[left][a] + pairs[right][a] >= floors[a]

    def require(a, need, own, active, values=stats, socket_attrs=None):
        nonlocal model
        if not need:
            return
        if socket_attrs:
            values = {k: values[k] - socket_attrs.get(k, 0) for k in ATTR}
        if s["adaptive"]:
            tests = [lp.LpVariable(f"adaptive{len(model.constraints)}_{k}", cat="Binary") for k in ATTR]
            model += lp.lpSum(tests) == active
            for k, flag in zip(ATTR, tests):
                model += values[k] >= (need + own.get(k, 0)) * flag
        else:
            model += values[a] >= (need + own.get(a, 0)) * active

    for a in ATTR:
        require(a, int(s["extra"].get(a) or 0), {}, 1)
        model += stats[a] >= 0
    for i, available in choices.items():
        for key, x in available.items():
            o = s["bundles"][i]["options"][key]
            for a in ATTR:
                slot = s["bundles"][i]["slot"]
                if slot in pairs:
                    other = ws.SWAPS[ws.SWAPS.index(slot) ^ 1]
                    values = {k: shared[k] + pairs[other][k] for k in ATTR}
                    require(a, o["req"].get("req_" + a, 0), {}, x, values)
                else:
                    require(a, o["req"].get("req_" + a, 0), o["own"], x, socket_attrs=aug_attrs.get(slot))

    runes, costs = [], []
    for k, code, name, amount, en in () if enhanced else RUNE:
        n = lp.LpVariable(code, 0, 20, cat="Integer")
        runes.append(n)
        costs.append(n * units(s["rates"][code]))
        stats[k] += amount * n
    replaced = lp.lpSum(y for y, _ in swaps.values())
    model += lp.lpSum(runes) <= lp.lpSum(holes) + replaced
    model += lp.lpSum(runes) >= replaced
    deficits = []
    if s.get("_spirit_balance") is not None:
        from p2f_staged_purchase import spirit
        balance = lp.LpAffineExpression(constant=s["_spirit_balance"])
        for i, available in choices.items():
            bundle = s["bundles"][i]
            if bundle["slot"] in ws.SWAPS:
                continue
            opts = bundle["options"]
            old = spirit(opts[""])
            balance += lp.lpSum((spirit(opts[key]) - old) * x for key, x in available.items() if key)
        model += balance >= 0
    for k in RES[:3]:
        if allow_shortfall or s.get("jewels_only"):
            deficit = lp.LpVariable("missing_" + k, 0)
            deficits.append(deficit)
            model += stats[k] + deficit >= 75
            if s.get("jewels_only") or s.get("_progressive"):
                model += stats[k] >= min(75, s["base"][k])
        else:
            model += stats[k] >= max(75, s.get("_verified_res", {}).get(k, 75))
    if s.get("_stage_limit"):
        model += lp.lpSum(x for i,opts in choices.items() if s["bundles"][i]["lock"] is None
                          for key,x in opts.items() if key) <= s["_stage_limit"]
    targets = needs.add_constraints(s, model, lp, choices, stats, aug_vars)
    chaos_gap = lp.LpVariable("chaos_gap", 0)
    model += chaos_gap >= s["chaos"] - stats["chaos"]
    cost = lp.lpSum(prices + costs)
    total = cost + spent(s)
    gap = lp.LpVariable("extra_cash", 0, cat="Integer")
    if s["budget"] is not None:
        model += total <= s["budget"] + (gap if rescue else 0)

    # Apply hard bounds before pinning any optimum, including resistance shortfall.
    if economy:
        if s.get("_sustain_control"):
            model += lp.lpSum(mana_changes) >= 0
            model += lp.lpSum(measured_axes[0]) >= 0
            model += lp.lpSum(measured_axes[1]) >= 0
        if s.get("_measured_only"):
            # A linear guide for this one control, never proof of combined gain.
            for values in measured_axes:
                model += lp.lpSum(values) >= 0
            model += lp.lpSum(measured_axes[0] + measured_axes[1]) >= 1
        model += stats["chaos"] >= min(75, s["base"]["chaos"])

    def minimize(expr, pin=True):
        nonlocal model
        objective = lp.lpSum([expr])
        if not len(objective):
            return True
        model.setObjective(objective)
        # CBC on Windows can deadlock joining a single worker past the elapsed limit.
        # Zero runs serial branch-and-bound in the main thread.
        status = _solve_model(model,2 if economy or s.get("_optional_stage") else 12)
        if status == lp.LpStatusInfeasible:
            return False
        if status != lp.LpStatusOptimal or model.sol_status != lp.LpSolutionOptimal:
            raise ValueError("求解超时，未判定无解。请缩小采购范围后重试。")
        if pin:
            model += objective <= round(lp.value(objective), 5) + 0.00001
        return True

    if rescue:
        if s["budget"] is not None and not minimize(gap):
            return None
        if not minimize(lp.lpSum(losses)):
            return None
        if not minimize(lp.lpSum(x[0] for x in locks.values())):
            return None
    # Every unfilled requested jewel costs one position, regardless of item score.
    if deferred and not minimize(lp.lpSum(deferred.values())):
        return None
    if deficits and not minimize(lp.lpSum(deficits)):
        return None
    if goal == "cost" and not minimize(cost):
        return None
    if swaps:
        if not minimize(replaced):
            return None
        # A pinned zero replacement count fixes every binary replacement to zero.
        if lp.value(replaced)>0.5 and not minimize(lp.lpSum(y * r["loss"] for y, r in swaps.values())):
            return None
    if economy:
        scores.append(-50 * cost / max(1, available_cash))
    elif goal == "offense":
        # Preserve current chaos up to the tier target. Extra chaos competes with offense.
        current_gap = lp.LpVariable("current_chaos_gap", 0)
        model += current_gap >= min(s["chaos"], s["base"]["chaos"]) - stats["chaos"]
        if not minimize(current_gap):
            return None
        scores.append(-chaos_gap)
    elif goal != "value" and not minimize(chaos_gap):
        return None
    if protection and not economy:
        loss = lp.LpVariable("protected_loss", 0)
        model += loss >= -lp.lpSum(protection)
        if not minimize(loss):
            return None
    for j, row in enumerate(preferences):
        if hits[j]:
            fulfilled = lp.LpVariable(f"pref{j}", lowBound=0, upBound=row["count"])
            model += fulfilled <= lp.lpSum(hits[j])
            scores.append(250 * fulfilled)  # 25 quality points per matching item, capped at requested count.
    score = lp.lpSum(scores) - 0.01 * lp.lpSum(points.values())
    if goal == "value":
        # Fractional optimization over incremental score and new spending (1 E regularizer).
        baseline = sum(
            round(option_score(s, b, b["options"][b["lock"] or ""], goal) * 10)
            for b in s["bundles"]
        )
        baseline += 250 * sum(min(row["count"], row["matched"]) for row in prefs.progress(
            s, {"ids": [b["lock"] or "" for b in s["bundles"]]}))
        gain = score - baseline + max(0, s["chaos"] - s["base"]["chaos"]) - chaos_gap
        ratio = 0
        for _ in range(8):
            if not minimize(ratio * cost - gain + 0.00001 * cost, False):
                return None
            updated = max(0, lp.value(gain)) / (10 + lp.value(cost))
            if abs(updated - ratio) < 1e-7:
                break
            ratio = updated
    elif not minimize(-score + 0.00001 * cost, False):
        return None
    selected = [next(k for k, x in choices[i].items() if x.value() > 0.5) for i in choices]
    changes = []
    for i, (_, resale, loss) in locks.items():
        b = s["bundles"][i]
        if selected[i] != b["lock"]:
            changes.append({"i": i, "old": b["lock"], "resale": resale, "loss": loss})
    gems = []
    for n, (k, code, name, amount, en) in zip(runes, RUNE):
        cnt = round(n.value())
        if cnt:
            gems.append(
                {
                    "name": name,
                    "cnt": cnt,
                    "cost_ex": round(cnt * s["rates"][code], 1),
                    "pob_line": f"+{cnt * amount}% to {en} Resistance",
                }
            )
    # The LP pools equivalent armour sockets. Assign concrete locations only after selection.
    locations, placements, removed = [], [], []
    names = [g["name"] for g in gems for _ in range(g["cnt"])]
    for i, key in enumerate(selected):
        b = s["bundles"][i]
        o = b["options"][key]
        slot = b["slot"]
        count = o.get("free", o["holes"])
        locations.extend([(int(bool(key)), slot, "空孔")] * count)
        locations.extend([(2, slot, "打孔")] * (o["holes"] - count))
        for position in range(len(replacements(o)) if not enhanced else 0):
            y, old_rune = swaps[i, key, position]
            if y.value() > 0.5:
                placements.append(dict(slot=slot, action="替换", name=names.pop(), **old_rune))
                removed.append(f"-{old_rune['amount']}% to {old_rune['en']} Resistance")
    for name, (_, slot, action) in zip(names, sorted(locations)):
        placements.append(dict(slot=slot, action=action, name=name))
    if enhanced:
        p2f_augments.materialize(s, selected, aug_vars, gems, placements, removed)
    full = round(lp.value(total))
    return {
        "ids": selected,
        "achieved": {k: round(lp.value(v), 2) for k, v in targets.items()},
        "deferred": [i for i in deferred if not selected[i]],
        "changes": changes,
        "total": full,
        "extra": max(0, full - s["budget"]) if s["budget"] is not None else 0,
        "stats": {k: round(lp.value(v), 1) for k, v in stats.items()},
        "points": {k: round(x.value()) for k, x in points.items()},
        "transfers": attributes.selected(s, transfers),
        "sockets": 0,
        "placements": placements,
        "removed_rune_lines": removed,
        "res_gaps": {k: round(75 - lp.value(stats[k]), 1) for k in RES[:3] if lp.value(stats[k]) < 75},
        "runes": gems,
        "finishes": [op for y, op in finishes if y.value() > 0.5],
    }
