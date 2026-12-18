"""Bounded, opt-in low-level gem and reservation trials against the actual buyer."""

import re
from functools import lru_cache
from xml.etree import ElementTree as ET

import p2f_joint_search as joint
import p2f_purchase_evidence as ev
from p2f_expert_pob import selected


def mismatch(observed, stats):
    values = str((observed or {}).get("属性(力/敏/智)", "")).split("/")
    if len(values) != 3 or not all(v.strip().isdigit() for v in values):
        return []
    return [
        f"{cn} 国服 {int(value)} / PoB {stats[key]:g}"
        for key, cn, value in zip(("Str", "Dex", "Int"), ("力量", "敏捷", "智慧"), values, strict=True)
        if stats.get(key) is not None
        and abs(int(value) - stats[key]) >= 5
        and stats[key] < (stats.get("Req" + key) or 0)
        and int(value) > stats[key]
    ]


@lru_cache(maxsize=1)
def level_tables():
    from pathlib import Path

    from p2f_pob_calc import POB2_DIR

    data = Path(POB2_DIR) / "Data"
    gems = {}
    for part in (data / "Gems.lua").read_text("utf8").split('\n\t["')[1:]:
        key = part.split('"', 1)[0]
        tier = re.search(r"\bTier = (\d+)", part)
        if tier and key.startswith("Metadata/Items/Gems/SkillGem") and "Ascendancy" not in key:
            gems[key] = (int(tier[1]), {k: int(v) for k, v in re.findall(r"req(Str|Dex|Int) = (\d+)", part)})
    tables = {}
    for path in (data / "Skills").glob("act_*.lua"):
        for part in path.read_text("utf8").split('\nskills["')[1:]:
            skill = part.split('"', 1)[0]
            levels = part.partition("\n\tlevels = {")[2].partition("\n\t},")[0]
            table = {
                int(i): int(l)
                for i, l in re.findall(r"\[(\d+)\] = \{[^\n]*?\blevelRequirement = (\d+)", levels)
            }
            if table:
                tables[skill] = table
    return gems, tables


def editable(xml, protected=()):
    primary, names = ev.selected_skills(xml)
    if not primary or not names:
        return {}
    root = ET.fromstring(xml)
    if isinstance(protected, str):
        protected = [protected]
    names = names.union(str(x).casefold() for x in protected)
    tiers, tables = level_tables()
    result = {}
    for i in range(1, len(root.findall(".//Skill")) + 1):
        if i == primary:
            continue
        try:
            group = selected(root, i)
        except ValueError:
            continue
        gem = group.find("Gem")
        if (
            group.get("enabled") == "false"
            or group.get("source") or group.get("p2fGrantedBy")
            or group.get("includeInFullDPS") == "true"
            or gem is None
            or gem.get("enabled") == "false"
            or gem.get("nameSpec", "").casefold() in names
            or any("Support" not in child.get("skillId", "") for child in group.findall("Gem")[1:])
        ):
            continue
        table = tables.get(gem.get("skillId"), {})
        tier, weights = tiers.get(gem.get("gemId"), (0, {}))
        level = int(gem.get("level") or 0)
        if tier and level in table and gem.get("nameSpec"):
            result[i] = (gem.get("nameSpec"), level, tier, table, weights)
    return result


def apply(xml, choice, level, protected=()):
    """Revalidate exact groups and gem levels on confirmation and every replay."""
    allowed = editable(xml, protected)
    root = ET.fromstring(xml)
    seen = set()
    for edit in choice.get("levels", []):
        i = edit["group"]
        row = allowed.get(i)
        new = edit["to"]
        if (
            i in seen
            or not row
            or row[:2] != (edit["skill"], edit["from"])
            or not row[2] <= new < row[1]
            or row[3].get(new, 999) > level
        ):
            raise ValueError("过渡技能已变化，请重新试算")
        selected(root, i).find("Gem").set("level", str(new))
        seen.add(i)
    source = ET.tostring(root, encoding="unicode")
    if choice.get("reservation"):
        r = choice["reservation"]
        if any(i not in allowed or i in seen for i in r.get("groups") or [r["group"]]):
            raise ValueError("不可停用受保护技能")
        source = joint.apply_reservation(source, r)
    return source


def requirements(req, weights):
    # Match CalcTools.getGemStatRequirement to shortlist levels only.
    # The combined result still has to pass a native PoB run.
    for key, multi in weights.items():
        n = int((5 + (req - 3) * 1.7) * (multi / 100) ** 0.9 + 0.5) + 4
        if n >= 8:
            yield key, n


def suggest(xml, level, protected=(), *, base=None):
    if not 1 <= level <= 80:
        return
    allowed = editable(xml, protected)
    if not allowed:
        return
    if base is None:
        result = ev.batch(xml, [{"id": "base", "xml": xml}], timeout_sec=12)
        base = (result.get("batch") or {}).get("base") if result.get("ok") else None
    if not base or base.get("unverified_skill"):
        return
    # Lowering a secondary gem below the main skill's own requirements
    # cannot remove that bottleneck. Keep the highest usable level.
    root = ET.fromstring(xml)
    primary, _ = ev.selected_skills(xml)
    main = selected(root, primary).find("Gem")
    if main is None:
        return
    tiers, tables = level_tables()
    main_req = tables.get(main.get("skillId"), {}).get(int(main.get("level") or 0))
    if main_req is not None and main_req > level and tiers.get(main.get("gemId"), (0,))[0]:
        return
    lower_bound = dict(requirements(main_req, tiers.get(main.get("gemId"), (0, {}))[1])) if main_req else {}
    stats = base.get("stats", {})
    if not all(isinstance(stats.get(k), (int, float)) for k in ("Str", "Dex", "Int")):
        return
    caps = {k: max(stats.get(k) or 0, lower_bound.get(k, 0)) for k in ("Str", "Dex", "Int")}

    def burden(row):
        gaps = joint.deficits(base, row)
        return sum(gaps.get(k, 0) for k in ("str", "dex", "int", "spirit"))

    initial = burden(base)
    if not initial and not any(table[old] > level for _, old, _, table, _ in allowed.values()):
        return
    reservations = [None]
    if (base.get("stats", {}).get("SpiritUnreserved") or 0) < 0:
        for r in joint.spirit_review(xml, 16):
            if all(i in allowed for i in r.get("groups") or [r["group"]]):
                reservations.append(r)
    trials = {}
    for r in reservations:
        skip = set((r.get("groups") or [r["group"]]) if r else [])
        mandatory = []
        targeted = []
        impossible = False
        for i, (name, old, tier, table, weights) in allowed.items():
            if i in skip:
                continue
            levels = [v for v, req in table.items() if tier <= v <= old and req <= level]
            if not levels:
                impossible = True
                break
            new = max(levels)
            affordable = max(
                (v for v in levels if all(caps.get(k, 0) >= n for k, n in requirements(table[v], weights))),
                default=new,
            )
            if new < old:
                mandatory.append({"group": i, "skill": name, "from": old, "to": new})
            if affordable < new:
                targeted.append({"group": i, "skill": name, "from": old, "to": affordable})
        if impossible:
            continue

        def offer(edits, r=r):
            if edits or r:
                choice = {"levels": edits, "reservation": r}
                trials.setdefault(apply(xml, choice, level, protected), choice)

        offer(mandatory)
        if targeted:
            for subset in [targeted, *[[edit] for edit in targeted[:4]]]:
                overrides = {x["group"] for x in subset}
                offer([x for x in mandatory if x["group"] not in overrides] + subset)
    if not trials:
        return
    scenes = [{"id": str(i), "xml": v} for i, v in enumerate(trials)]
    result = ev.batch(xml, scenes, timeout_sec=24)
    if not result.get("ok"):
        return
    best = None
    for i, choice in enumerate(trials.values()):
        row = result["batch"].get(str(i), {})
        gain = ev.gain(base, row)
        stats = row.get("stats", {})
        if (
            not gain
            or min(gain) < 0
            or row.get("unverified_skill")
            or ev.tradeoffs(base, row)
            or stats.get("SpiritUnreserved") is None
            or stats["SpiritUnreserved"] < 0
            or any(stats.get(k) is None for k in ("Str", "Dex", "Int"))
            or base.get("supports") != row.get("supports")
        ):
            continue
        remaining = burden(row)
        if any(
            joint.deficits(base, row).get(k, 0) > joint.deficits(base, base).get(k, 0)
            for k in ("str", "dex", "int", "fire", "cold", "light", "accuracy")
        ):
            continue
        if remaining > initial or (
            remaining == initial and not any(t[3][t[1]] > level for t in allowed.values())
        ):
            continue
        r = choice["reservation"]
        cost = len(choice["levels"]) + (len(r.get("groups") or [r["group"]]) if r else 0)
        rank = (remaining, cost, -sum(gain))
        if best is None or rank < best[0]:
            best = (
                rank,
                dict(choice, remaining=stats["SpiritUnreserved"], gaps=joint.deficits(base, row), gain=gain),
            )
    return best[1] if best else None


def describe(choice):
    lines = [f"{e['skill']} {e['from']}→{e['to']}级" for e in choice["levels"]]
    if choice["reservation"]:
        lines.append("停用 " + choice["reservation"]["skill"])
    lines.append(f"剩余精魂 {choice['remaining']:g}")
    for k, cn in zip(("str", "dex", "int"), "力敏智", strict=True):
        if choice["gaps"].get(k):
            lines.append(f"{cn}仍缺{choice['gaps'][k]}")
    return "，".join(lines)
