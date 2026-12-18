"""Shared PoB assumptions and random unique matching for purchasing only."""
import re
import xml.etree.ElementTree as ET


def random_unique(*names):
    from p2f_unique_pools import special
    return bool(special(*names)) or any("帝王的霸权" in str(n) for n in names)


def identity(line):
    text = re.sub(r"^\[[^\]]+\]\s*", "", str(line))
    return re.sub(r"\d+(?:\.\d+)?", "#", text).strip().lower()


def target_stats(entry, stats, norm):
    # Prefer exact, scalable damage stats. Do not fuzzy-match e.g. minion or attack-only versions.
    result = {}
    for line in entry.get("mods") or []:
        text = identity(line)
        bonus = re.fullmatch(r"gain #% of damage as extra (fire|cold|lightning|chaos) damage", text)
        if bonus:
            element = dict(fire="火焰", cold="冰霜", lightning="闪电", chaos="混沌")[bonus[1]]
            text = f"获得等同于#%伤害的额外{element}伤害"
        sid = stats.get(norm(text))
        if sid:
            result[sid] = 0 if "额外" in text and "伤害" in text else 1
    return sorted(result, key=result.get)


def steady(xml):
    """Do not inherit unproven uptime from a target profile. Keep encounter settings intact."""
    if not xml or "<Input" not in xml:
        return xml
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return xml
    changed = False
    for node in root.iter("Input"):
        key = node.get("name", "").lower()
        if (key in ("multiplierrage", "bannerplanted", "bannervalour")
                or key.startswith(("usepowercharges", "usefrenzycharges", "useendurancecharges"))
                or ("charge" in key and key.startswith(("multiplier", "override", "condition")))
                or (key.startswith(("condition", "multiplier")) and
                    any(w in key for w in ("recently", "killed", "onkill", "onhit", "beenhit")))):
            for field, value in (("boolean", "false"), ("number", "0")):
                if node.get(field) not in (None, value):
                    node.set(field, value)
                    changed = True
    return ET.tostring(root, encoding="unicode") if changed else xml


def selected_skills(xml):
    """Return the exported socket group and its enabled active skills."""
    if not xml or "<Skills" not in xml:
        return None, None
    from p2f_expert_pob import selected
    try:
        root = ET.fromstring(xml)
        index = int(root.find("Build").get("mainSocketGroup", "1"))
        group = selected(root,index)
    except (ValueError, AttributeError, ET.ParseError):
        return None, set()
    names = {g.get("nameSpec","").strip().casefold() for g in group.findall("Gem")
             if g.get("enabled") != "false" and not g.get("skillId","").startswith("Support")
             and "SupportGem" not in g.get("gemId","")}
    names.discard("")
    if "demon magus" in names:
        names.add("summon demon magus")
    return index,names


def batch(xml, scenarios, **kwargs):
    import p2f_pob_calc as pc

    rows = [dict(r, xml=steady(r["xml"])) if r.get("xml") else r for r in scenarios]
    index, expected = selected_skills(xml)
    if index and expected and not kwargs.get("skill_name"):
        kwargs.setdefault("main_skill_group",index)
    if expected and not kwargs.get("skill_name") and kwargs.get("main_skill_group")==index:
        names=expected-{"summon demon magus"}
        if len(names)==1:
            name=next(iter(names))
            if re.fullmatch(r"[a-z0-9 '.-]+",name):
                def mark(source):
                    return re.sub(r"<Build(?=[ />])",'<Build p2fActiveGem="'+name+'"',source,count=1)
                xml=mark(xml)
                rows=[dict(r,xml=mark(r["xml"])) if r.get("xml") else r for r in rows]
    # A different listing or price can produce exactly the same PoB input.
    # Reuse only within this call, with identical XML and modifiers.
    unique, aliases, first = [], {}, {}
    for row in rows:
        if row.get("id") and row.get("xml") and set(row) <= {"id", "xml", "custom_mods"}:
            key = (row["xml"], row.get("custom_mods") or "")
            if key in first:
                aliases[row["id"]] = first[key]
                continue
            first[key] = row["id"]
        unique.append(row)
    result = pc.batch_what_if_pob_xml(steady(xml), unique, **kwargs)
    if aliases and result.get("ok"):
        from copy import deepcopy
        batch_rows = result.get("batch", {})
        for alias, original in aliases.items():
            if original in batch_rows:
                batch_rows[alias] = deepcopy(batch_rows[original])
                if "id" in batch_rows[alias]:
                    batch_rows[alias]["id"] = alias
    if expected is not None and result.get("ok"):
        for row in result.get("batch",{}).values():
            actual = (row.get("main_skill") or "").strip().casefold()
            if actual not in expected:
                row["unverified_skill"] = actual or "unknown"
                row["dps_after"] = None
    return result


def gain(ref, row):
    import math

    if not ref.get("main_skill") or ref["main_skill"] != row.get("main_skill"):
        return None
    old_set, new_set = ((v.get("stats") or v.get("attributes") or {}).get("P2FWeaponSet") for v in (ref, row))
    if old_set and new_set and old_set != new_set:
        return None
    fields = ("dps_after", "ehp_after")
    if not all(isinstance(r.get(k), (float, int)) and math.isfinite(r[k]) and r[k] > 0
               for k in fields for r in (ref, row)):
        return None
    return tuple(100 * (row[k] / ref[k] - 1) for k in fields)


MANA_FIELDS = ("ManaCost", "ManaPerSecondCost", "ManaUnreserved", "ManaRegenRecovery",
               "NetManaRegen", "ManaPercentCost", "TotalBuildDegen")


def mana_balance(st):
    """PoB accounts for cooldowns/repeats. No assumed flask, leech or kill income."""
    import math
    cost, demand, pool = (st.get(k) for k in MANA_FIELDS[:3])
    recovery = st.get("NetManaRegen")
    if recovery is None and not st.get("TotalBuildDegen"):
        recovery = st.get("ManaRegenRecovery")
    if (not all(type(v) in (int,float) and math.isfinite(v) for v in (cost,demand,pool,recovery))
            or min(cost,demand,pool)<0 or (cost>0 and not demand) or st.get("ManaPercentCost")):
        return None
    return dict(per_second=demand, regen=recovery, net=recovery-demand, pool=pool,
                sustainable=pool>=cost and recovery>=demand)


def mana_delta(before,after):
    """Single-slot hint only. Revalidate on the whole character."""
    old,new = (mana_balance(r.get("metrics") or r.get("stats") or {}) for r in (before,after))
    if old and new:
        return round(new["net"] - old["net"],3)


def mana_issue(a,b):
    old, new = mana_balance(a), mana_balance(b)
    x,y = a.get("ManaCost"),b.get("ManaCost")
    if y is not None and b.get("ManaUnreserved") is not None and y>b["ManaUnreserved"]:
        return "可用魔力不足以支付单次消耗"
    if new and new["sustainable"]:
        return None
    if x is not None and y is not None and y>x+1e-6:
        return f"单次魔力消耗 {x:g} → {y:g}"
    if old and new and new["net"]<min(0,old["net"])-1e-6:
        return f"每秒魔力缺口 {max(0,-old['net']):.2f} → {-new['net']:.2f}"
    return None


def swap_risk(before, after):
    """Single-item warnings for a conservative search, never a whole-set veto."""
    a, b = (r.get("metrics") or r.get("stats") or {} for r in (before, after))
    return bool(mana_issue(a, b) or any(
        a.get(k) is not None and b.get(k) is not None and sign * (b[k] - a[k]) > 1e-6
        for k, sign in (("EffectiveMovementSpeedMod", -1), ("LifeCost", 1))
    ))


def tradeoffs(before, after, *, confirm=False):
    """Only compare fields present on both native PoB rows."""
    a, b = (r.get("metrics") or r.get("stats") or {} for r in (before, after))
    issues = []
    for key, name, sign in (("EffectiveMovementSpeedMod", "移速", -1),
                            ("LifeCost", "单次生命消耗", 1)):
        x, y = a.get(key), b.get(key)
        if x is not None and y is not None and sign * (y - x) > 1e-6:
            issues.append(f"{name} {x:g} → {y:g}")
    if issue := mana_issue(a,b):
        issues.append(issue)
    old_chaos, new_chaos = a.get("ChaosResist"), b.get("ChaosResist")
    if old_chaos is not None and new_chaos is not None and new_chaos < old_chaos:
        issues.append(f"混沌抗性 {old_chaos:g}% → {new_chaos:g}%")
    if b.get("SpiritUnreserved") is not None and b["SpiritUnreserved"] < 0:
        issues.append(f"剩余精魂 {b['SpiritUnreserved']:g}")
    delta = gain(before, after)
    if delta and (max(delta) < 0 or (confirm and min(delta) <= -10 + 1e-9)):
        issues.append(f"DPS {delta[0]:+.1f}%、EHP {delta[1]:+.1f}%")
    return issues


def efficiency(before, after, cost_ex):
    """Realized or quoted spend, never the entire cap. No ratio for free changes."""
    import math
    if (not isinstance(cost_ex, (float, int)) or not math.isfinite(cost_ex) or cost_ex <= 0
            or before.get("unverified_skill") or after.get("unverified_skill")):
        return None
    delta = gain(before, after)
    if delta is None:
        return None
    return {
        "dps_per_e": (after["dps_after"] - before["dps_after"]) / cost_ex,
        "ehp_per_e": (after["ehp_after"] - before["ehp_after"]) / cost_ex,
        "dps_pct_per_e": delta[0] / cost_ex,
        "ehp_pct_per_e": delta[1] / cost_ex,
    }


def net(d, e, cost, state):
    # Score verified gains over the same baseline. Penalize expensive marginal
    # upgrades more near the cap. Preserve the existing full-budget hurdle.
    weight = {"offense": 0.8, "defense": 0.2}.get(state.get("goal"), 0.5)
    gain = weight * d + (1 - weight) * e
    cap = state.get("budget")
    if not cap or cost <= 0:
        return gain
    share = cost / cap
    # Bounded efficiency premium. A cheap microscopic gain cannot dominate the build.
    per_budget = max(0, gain) / share
    premium = min(1.0, max(0, gain) * .1) * per_budget / (per_budget + 20)
    return gain - 5 * share + premium * max(0, 1-share)
