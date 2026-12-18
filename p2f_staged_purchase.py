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
    guide = dict(s, _spirit_balance=remaining)
    if partial:
        guide.update(_progressive=True, goal="cost")
    goals = [guide.get("goal", "balanced")]
    if include_cost and "cost" not in goals:
        goals.append("cost")
    for goal in goals:
        try:
            p = solve(dict(guide, goal=goal), allow_shortfall=partial)
        except ValueError as exc:
            if not partial or "求解超时" not in str(exc):
                raise
            s["notice"] = s.get("notice", "") + "分阶段求解超时，未判定无解。"
            return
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
