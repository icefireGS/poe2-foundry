"""Extra budget-feasible solves. Only PoB may promote an estimate to a recommendation."""
import math
import re

import p2f_purchase_evidence as evidence
from p2f_purchase_solver import solve


def spirit(item):
    if "measured_spirit" in item:
        return item["measured_spirit"]
    if "spirit" in item.get("global_stats", {}):
        return item["global_stats"]["spirit"]
    return sum(int(m[1]) for line in item.get("mods", [])
               if (m := re.fullmatch(r"(?:\[.*?\])?\s*\+?(\d+)\s*(?:精魂|to Spirit)", str(line).strip())))


def candidates(s, remaining, *, partial=False, include_cost=True):
    """Keep explicit requirements, locks and caps. Test spirit against gains over worn gear."""
    guide = dict(s, _spirit_balance=remaining, _optional_stage=True)
    if partial:
        guide.update(_progressive=True, goal="cost")
    goals = [guide.get("goal", "balanced")]
    if include_cost and "cost" not in goals:
        goals.append("cost")
    for goal in goals:
        try:
            p = solve(dict(guide, goal=goal), allow_shortfall=partial)
        except ValueError as exc:
            if "求解超时" not in str(exc):
                raise
            s["notice"] = s.get("notice", "") + "分阶段求解超时，未判定无解。"
            continue
        if p and not (p["deferred"] or p["removed_rune_lines"] or p["changes"] or p["extra"]):
            yield p


def progress(before, after):
    """A staged purchase must be wearable now and reduce an actual shortfall."""
    gain = evidence.gain(before, after)
    if (not gain or min(gain) < 0 or evidence.tradeoffs(before, after)
            or any(r.get("unverified_skill") for r in (before, after))):
        return None
    st = after.get("stats") or after.get("metrics") or {}
    attrs = after.get("attributes") or st
    if st.get("SpiritUnreserved") is None or st["SpiritUnreserved"] < 0:
        return None
    for k in ("Str", "Dex", "Int"):
        if attrs.get(k) is None or attrs.get("Req"+k) is None or attrs[k] < attrs["Req"+k]:
            return None
    gaps = []
    for row in (before, after):
        stats = row.get("stats") or {}
        totals = row.get("resTotal") or [stats.get(k+"ResistTotal") for k in ("Fire","Cold","Lightning")]
        if len(totals) < 3 or any(x is None or not math.isfinite(x) for x in totals[:3]):
            return None
        gaps.append([max(0, 75-x) for x in totals[:3]])
    old, new = gaps
    if not sum(new) or sum(new) >= sum(old) or any(x > y for x, y in zip(new, old)):
        return None
    return dict(before=old, after=new, reduced=sum(old)-sum(new))


def complementary_goals(s):
    """Use the same hard constraints and listings for every search direction."""
    directions = ("balanced", "offense", "defense")
    return [g for g in directions if g != s["goal"]] if s.get("goal") in directions else []


def economical(s, remaining, *, measured=False):
    """One extra affordable trade-off, with final gains measured on the whole set."""
    from p2f_joint_search import mechanism_review
    from p2f_purchase_solver import spent, units

    cap = s.get("budget")
    if cap is None or cap <= spent(s) or s.get("goal") not in ("balanced", "offense", "defense"):
        return None
    if remaining is None or s.get("jewels_only"):
        return None
    bundles = []
    for b in s["bundles"]:
        if b["lock"] is not None:
            bundles.append(b)
            continue
        opts = {"": b["options"][""]}
        for key, item in b["options"].items():
            if not key or units(item.get("price_ex")) > cap - spent(s):
                continue
            if measured and not (item.get("fit") or {}).get("trial"):
                continue
            if mechanism_review({"bundles": [b]}, {"ids": [key]}):
                continue
            # Retain movement on this control only. The ordinary solver can still upgrade boots.
            if b["slot"] == "鞋子" and not b["required"] and not s.get("_joint_boots"):
                continue
            opts[key] = item
        bundles.append(dict(b, options=opts))
    try:
        plan = solve(dict(s, bundles=bundles, _spirit_balance=remaining, _economy=True, _measured_only=measured))
    except ValueError as exc:
        if "求解超时" not in str(exc):
            raise
        return None
    if plan and plan["total"] > spent(s) and not any(
        plan[k] for k in ("changes", "extra", "deferred", "removed_rune_lines", "res_gaps")
    ):
        return plan
    return None


def correction(s, plan, remaining):
    """One provisional joint retry; preserve the original character and user floors."""
    import p2f_purchase_attributes as attrs
    from p2f_purchase_solver import RES
    after = (plan.get("pob") or {}).get("after") or {}
    if not plan.get("stats") or after.get("unverified_skill"):
        return None
    retry = attrs.retry_state(s, plan, after.get("attributes"))
    targets = {}
    for k, actual in zip(RES[:3], after.get("resTotal") or ()):
        if actual is not None and actual < 75 and k in plan["stats"]:
            targets[k] = max(75, math.ceil(plan["stats"][k] + 75 - actual))
    balance = remaining
    measured = (after.get("metrics") or {}).get("SpiritUnreserved")
    if measured is not None and measured < 0 and remaining is not None:
        from p2f_weapon_sets import SWAPS
        delta = sum(spirit(b["options"][k]) - spirit(b["options"][""])
                    for b,k in zip(s["bundles"],plan["ids"]) if k and b["slot"] not in SWAPS)
        balance = min(remaining, measured - delta)
    if not retry and not targets and balance == remaining:
        return None
    return dict(retry or s, _verified_res=targets, _spirit_balance=balance)


def conservative(s, remaining):
    """One extra measured control without costly skill or movement changes."""
    if remaining is None or s.get("jewels_only"):
        return
    restricted = []
    removed = False
    for b in s["bundles"]:
        if b["lock"] is not None:
            restricted.append(b)
            continue
        opts = {k: o for k, o in b["options"].items() if not k or not (o.get("fit") or {}).get("swap_risk")}
        removed |= len(opts) != len(b["options"])
        restricted.append(dict(b, options=opts))
    if remaining < 0:
        # Restore reservation without buying another skill level or losing movement.
        stable = []
        for b in restricted:
            if b["lock"] is not None or b["required"]:
                stable.append(b)
                continue
            opts = {"": b["options"][""]}
            if b["slot"] not in ("主手武器", "鞋子"):
                for k, o in b["options"].items():
                    if k and not any(re.search(r"技能等级|level of .*skills", str(m), re.I)
                                     for m in o.get("mods", ())):
                        opts[k] = o
            stable.append(dict(b, options=opts))
        yield from candidates(dict(s, bundles=stable), remaining)
        # A rare glove or ring can be the only source of skill speed. Test keeping
        # slots whose measured substitutes all reduce damage; unprobed items are
        # still eligible in every other search.
        protected = list(stable)
        for i, b in enumerate(stable):
            if b["required"] or b["lock"] is not None:
                continue
            trials = [(o.get("fit") or {}).get("trial") for k,o in b["options"].items() if k]
            measured = [t["dps"] for t in trials if t and t.get("dps") is not None]
            if measured and max(measured) < -0.01:
                protected[i] = dict(b, options={"":b["options"][""]})
        if protected != stable:
            yield from candidates(dict(s, bundles=protected), remaining)
        # A small mana regression on one piece may be covered by another.
        # Try both measured-only and mixed baskets without the single-swap veto.
        if any((o.get("fit") or {}).get("mana_delta") for b in s["bundles"] for o in b["options"].values()):
            control = dict(s,_sustain_control=True,_optional_stage=True)
            for measured_only in (True,False):
                alt = economical(control, remaining, measured=measured_only)
                if alt:
                    yield alt
    if removed:
        clean = dict(s, bundles=restricted)
        alt = economical(clean, remaining, measured=True)
        if alt:
            yield alt
        if remaining < 0:
            # Measured-only probes may not include any affordable spirit source.
            # Let unmeasured armour repair the deficit but still verify the full basket.
            alt = economical(clean, remaining)
            if alt:
                yield alt
