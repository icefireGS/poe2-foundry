"""Weapon groups in PoB2. ItemSet/SkillSet are separate saved configurations."""

import re

SUFFIX = {1: "", 2: " Swap", 3: " Set 3"}
SWAPS = tuple(f"武器组{n}{hand}" for n in (2, 3) for hand in ("主手", "副手"))
SLOTS = {
    f"weapon {hand}{suffix}".lower(): ("主手武器", "副手")[hand - 1]
    if n == 1
    else SWAPS[(n - 2) * 2 + hand - 1]
    for n, suffix in SUFFIX.items()
    for hand in (1, 2)
}
for hand in (1, 2):
    SLOTS[f"weapon {hand} swap 2"] = SWAPS[hand + 1]


def canonical(slot):
    slot = slot.strip().replace("武器套III", "武器组3").replace("武器套II", "武器组2")
    return SLOTS.get(slot.lower(), slot)


def container(items):
    return next(
        (e for e in items.findall("ItemSet") if e.get("id") == items.get("activeItemSet", "1")), items
    )


def active(items):
    if items is None:
        return 1
    for node in (container(items), items):
        if node.get("weaponSet") in ("1", "2", "3"):
            return int(node.get("weaponSet"))
        if "useSecondWeaponSet" in node.attrib:
            return 2 if node.get("useSecondWeaponSet") == "true" else 1
    return 1


def binding_ids(value):
    """Normalize saved group ids before checking membership, without splitting multi-digit ids."""
    if isinstance(value, str):
        value = re.findall(r"\d+", value)
    elif isinstance(value, dict):
        value = [str(k).removeprefix("set") for k, on in value.items()
                 if str(on).lower() in ("true", "1")]
    elif not isinstance(value, (list, tuple, set)):
        value = [value]
    return list(dict.fromkeys(int(str(n).strip()) for n in value if str(n).strip() in ("1", "2", "3")))


def bindings(skill):
    # Do not infer an explicit assignment from a missing flag or the current view.
    return {n: skill.get(f"set{n}") == "true" for n in SUFFIX if skill.get(f"set{n}") in ("true", "false")}


def nodes(spec):
    if spec is None:
        return {}
    return {
        f"set{n}": [v.strip() for v in el.get("nodes", "").split(",") if v.strip().isdigit()]
        for n in SUFFIX
        if (el := spec.find(f"WeaponSet{n}")) is not None
    }


def spec(root):
    tree = root.find("Tree")
    if tree is None:
        return None
    specs = tree.findall("Spec")
    i = int(tree.get("activeSpec") or 1)
    return specs[i - 1] if 1 <= i <= len(specs) else next(iter(specs), None)


def select(root, skill, requested=None):
    items = root.find("Items")
    current = active(items)
    flags = bindings(skill)
    enabled = [n for n, v in flags.items() if v]
    target = requested if requested is not None else current
    if requested is None and flags and current not in enabled and enabled:
        target = enabled[0]
    if target not in SUFFIX or flags.get(target) is False or (flags and target not in enabled):
        raise ValueError("该技能未在所选武器组明确启用，请核对 PoB 绑定")
    if target != current:
        if items is None:
            raise ValueError("缺少武器组装备配置")
        group = container(items)
        if (
            target == 3
            and 3 not in enabled
            and not any("Set 3" in x.get("name", "") for x in group.findall("Slot"))
        ):
            raise ValueError("快照没有第三武器组")
        for node in (items, group):
            node.set("weaponSet", str(target))
            node.attrib.pop("useSecondWeaponSet", None)
    return target


def describe(root):
    """Compact context for experts even when a PoB trial fails."""
    items = root.find("Items")
    info = {"active": active(items), "weapons": {}, "groups": [], "passives": nodes(spec(root))}
    if items is not None:
        names = {
            i.get("id"): " / ".join((i.text or "").strip().splitlines()[1:3]) for i in items.findall("Item")
        }
        for slot in container(items).findall("Slot"):
            name = slot.get("name", "")
            if name.lower() in SLOTS and slot.get("itemId") in names:
                info["weapons"][canonical(name)] = names[slot.get("itemId")]
    skills = root.find("Skills")
    if skills is not None:
        groups = next(
            (e for e in skills.findall("SkillSet") if e.get("id") == skills.get("activeSkillSet", "1")),
            skills,
        )
        for index, sk in enumerate(groups.findall("Skill"), 1):
            gem = sk.find("Gem")
            row = {
                "group": index,
                "skill": (gem.get("nameSpec") or gem.get("skillId"))
                if gem is not None
                else sk.get("label"),
                "enabled": sk.get("enabled") != "false",
                "flags": bindings(sk),
            }
            if sk.get("source"):
                row["source"] = sk.get("source")
            if sk.get("slot"):
                row["slot"] = canonical(sk.get("slot"))
            info["groups"].append(row)
    return info


HANDS = {1: ("主手武器", "副手"), 2: SWAPS[:2], 3: SWAPS[2:]}


def hand_set(slot):
    return next((n for n, pair in HANDS.items() if slot in pair), None)


def objectives(root, gear, skills):
    """One stable comparison skill per equipped set. No cross-set fallback for missing bindings."""
    context = describe(root)
    build = root.find("Build")
    main = int(build.get("mainSocketGroup") or 0) if build is not None else 0
    plans, skipped = [], []
    for n, (hand, off) in HANDS.items():
        if n != 1 and hand not in gear:
            if hand in context["weapons"] or off in context["weapons"] or off in gear:
                skipped.append(f"第 {n} 组缺少锁定主手，未参与联算")
            continue
        choices = []
        for row in context["groups"]:
            flags = row["flags"]
            if not row["enabled"] or not row["skill"] or not flags.get(n, not flags and n == 1):
                continue
            slot = row.get("slot")
            if hand_set(slot) and (slot not in gear or hand_set(slot) != n):
                continue
            name = row["skill"]
            meta = skills.get(name.casefold(), {})
            tags = str(meta.get("tags", ""))
            role = (
                "位移"
                if any(t in tags for t in ("旅行", "位移"))
                else "增益"
                if any(t in tags for t in ("增益", "战吼", "光环"))
                else "输出"
            )
            # Prefer the primary damage skill when shared. Otherwise use a dedicated utility skill.
            dedicated = bool(flags) and sum(flags.values()) == 1
            priority = (
                row["group"] == main,
                not row.get("source"),
                dedicated,
                role == "输出",
                -row["group"],
            )
            choices.append(
                (
                    priority,
                    {
                        "number": n,
                        "group": row["group"],
                        "name": name,
                        "label": meta.get("name") or name,
                        "role": role,
                    },
                )
            )
        if not choices:
            if n == 1 and not context["groups"]:
                plans.append({"number": 1, "group": None, "name": None, "label": "", "role": "输出"})
                continue
            raise ValueError(f"第 {n} 武器组没有可核实的启用技能，请检查绑定。")
        plan = max(choices, key=lambda x: x[0])[1]
        plan["weapons"] = [gear[k] for k in (hand, off) if k in gear]
        plans.append(plan)
    return plans, skipped


def switch(xml, plan):
    if not plan["group"]:
        return xml
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml)
    items = root.find("Items")
    for el in (items, container(items)):
        el.set("weaponSet", str(plan["number"]))
        el.attrib.pop("useSecondWeaponSet", None)
    root.find("Build").set("mainSocketGroup", str(plan["group"]))
    return ET.tostring(root, encoding="unicode")
