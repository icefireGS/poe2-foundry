"""Shared PoB assumptions and random unique matching for purchasing only."""
import re
import xml.etree.ElementTree as ET


def random_unique(*names):
    text = " ".join(str(n or "") for n in names).lower()
    return any(k in text for k in ("泉井之心", "heart of the well", "妄想症", "megalomaniac", "帝王的霸权"))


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


def batch(xml, scenarios, **kwargs):
    import p2f_pob_calc as pc

    rows = [dict(r, xml=steady(r["xml"])) if r.get("xml") else r for r in scenarios]
    return pc.batch_what_if_pob_xml(steady(xml), rows, **kwargs)


def gain(ref, row):
    import math

    if not ref.get("main_skill") or ref["main_skill"] != row.get("main_skill"):
        return None
    fields = ("dps_after", "ehp_after")
    if not all(isinstance(r.get(k), (float, int)) and math.isfinite(r[k]) and r[k] > 0
               for k in fields for r in (ref, row)):
        return None
    return tuple(100 * (row[k] / ref[k] - 1) for k in fields)


def net(d, e, cost, state):
    # A full budget should buy at least 5 percentage points of weighted improvement.
    weight = {"offense": 0.8, "defense": 0.2}.get(state.get("goal"), 0.5)
    return weight * d + (1 - weight) * e - (5 * cost / state["budget"] if state.get("budget") else 0)
