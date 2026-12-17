"""Reconcile missing quest flags against a measured, fully worn character only."""

import re
import xml.etree.ElementTree as ET

import p2f_resistance as resistance

SPIRIT = (
    "questAct 1FreythornKing In The Mists",
    "questAct 3Azak BogIgnagduk",
    "questInterlude 3Kriar VillageLythara",
)
# Same decomposition as local PoB ImportTab.ImportQuestRewardConfig.
REWARDS = {0: (), 30: (0,), 40: (2,), 60: (0, 1), 70: (0, 2), 100: (0, 1, 2)}
ENDGAME = {
    "questAct 1ClearfellBeira": True,
    "questAct 1Ogham ManorCandlemass": True,
    "questAct 2Spires of DesharSisters of Garukhan Shrine": True,
    "questAct 3Jiquani's MachinariumBlackjaw": True,
    "questAct 4Eye of HinekoraSilent Hall": True,
    "questInterlude 2Khari CrossingMolten Shrine": True,
    "questInterlude 2QimahSeven Pillars": "+5% to all Elemental Resistances",
}


TRIBAL = "questAct 4Eye of HinekoraTribal Medicine"
PILLARS = "questInterlude 2QimahSeven Pillars"
TRIALS = {
    f"questAct 4Halls Of The Dead{name}'s Test": f"+5% to {element} Resistance"
    for name, element in (("Tawhoa", "Lightning"), ("Tasalio", "Cold"), ("Ngamahu", "Fire"))
}
GLOBAL = "% increased Global Armour, Evasion and Energy Shield"


def defence_trials(xml, flags):
    # Only reconsider an inferred choice. Keep the original XML and any explicit choices intact.
    if PILLARS not in flags:
        return
    root = ET.fromstring(xml)
    cfg = root.find("Config")
    if cfg is None:
        return
    cs = next((c for c in cfg.findall("ConfigSet") if c.get("id") == cfg.get("activeConfigSet", "1")), cfg)
    explicit = {i.get("name") for i in cs.findall("Input") if i.get("string") not in (None, "", "None")}
    for amount in (15, 30, 45):
        choices = {}
        if amount >= 30:
            choices[TRIBAL] = "30" + GLOBAL
        if amount in (15, 45):
            choices.update(TRIALS)
            choices[PILLARS] = "15" + GLOBAL
        if explicit.intersection(choices):
            continue
        candidate = ET.fromstring(xml)
        merged = {**flags, **choices}
        apply(candidate, merged)
        yield f"def{amount}", merged, ET.tostring(candidate, encoding="unicode")


def match_defence(actual, original, flags, trials, rows):
    fields = {
        k: int(actual[cn])
        for k, cn in (("Armour", "护甲"), ("EnergyShield", "能量护盾"))
        if str(actual.get(cn, "")).isdigit() and int(actual[cn]) > 0
    }
    if not fields or not all(k in original for k in fields):
        return flags, original

    def error(row):
        return max(abs(row[k] - v) / v for k, v in fields.items())

    stable = (
        "P2FWeaponSet",
        "Str",
        "Dex",
        "Int",
        "Life",
        "Mana",
        "Spirit",
        "SpiritUnreserved",
        *resistance.FIELDS,
    )
    best = error(original)
    choice = flags, original
    for key, options, _ in trials:
        row = rows.get(key, {})
        if not all(k in row for k in fields) or any(row.get(k) != original.get(k) for k in stable):
            continue
        # Allow a small residual for imperfect item reconstruction. Do not add a flat correction.
        diff = error(row)
        if (
            diff < best
            and diff <= 0.01
            and all(abs(row[k] - v) <= abs(original[k] - v) for k, v in fields.items())
        ):
            best = diff
            choice = options, row
    return choice


def reservation(groups):
    rows = []
    for group in groups:
        m = re.fullmatch(r"保留[:：]\s*(\d+)\s*(?:点)?精魂", group.get("cost") or "")
        if m:
            rows.append((group.get("main", ""), int(m[1])))
    return rows


def apply(root, flags):
    if not flags:
        return
    cfg = root.find("Config")
    if cfg is None:
        cfg = ET.SubElement(root, "Config", activeConfigSet="1")
    cid = cfg.get("activeConfigSet", "1")
    cs = next((v for v in cfg.findall("ConfigSet") if v.get("id") == cid), None)
    if cs is None:
        cs = ET.SubElement(cfg, "ConfigSet", id=cid)
    for el in cs.findall("Input"):
        if el.get("name") in flags:
            cs.remove(el)
    for k, v in flags.items():
        if k in SPIRIT or k in ENDGAME or k in TRIALS or k == TRIBAL:
            ET.SubElement(
                cs,
                "Input",
                name=k,
                **({"boolean": str(v).lower()} if isinstance(v, bool) else {"string": v}),
            )


def candidates(xml, level):
    yield "base", {}, xml
    for amount, ids in REWARDS.items():
        flags = {name: i in ids for i, name in enumerate(SPIRIT)}
        root = ET.fromstring(xml)
        apply(root, flags)
        yield str(amount), flags, ET.tostring(root, encoding="unicode")
        # Do not overwrite an explicit alternative Seven Pillars choice.
        selected = [
            i.get("string")
            for i in root.findall(".//ConfigSet/Input")
            if i.get("name") == "questInterlude 2QimahSeven Pillars"
        ]
        if level >= 65 and not any(
            v and v not in ("None", ENDGAME["questInterlude 2QimahSeven Pillars"]) for v in selected
        ):
            apply(root, ENDGAME)
            yield f"full{amount}", dict(flags, **ENDGAME), ET.tostring(root, encoding="unicode")


def select(rows, flags, s, char):
    """Require exact live-panel evidence. Never backfill missing Spirit from level or reservation."""
    actual = char["panelStats"]
    original = rows.get("base", {})
    if original.get("P2FWeaponSet") != 1:
        return {}, {}

    def matches(st):
        return st.get("P2FWeaponSet") == 1 and st.get("Spirit") == int(actual["精魂"])

    matching = [k for k, v in rows.items() if k in flags and matches(v)]
    if not matching:
        return {}, original

    # Only infer a bundle of defensive rewards if *all* independent observed fields agree.
    def verified(st):
        for k, cn in (("Life", "生命"), ("Mana", "魔力")):
            if str(st.get(k)) != str(actual.get(cn)):
                return False
        if any(st.get(k.title()) != char.get("attrs", {}).get(k) for k in ("str", "dex", "int")):
            return False
        for k, e, total in zip(resistance.KEYS, resistance.ELEMENTS, resistance.totals(st)):
            if st.get(e + "Resist") != char.get("res", {}).get(k):
                return False
            if k in s.get("manualRes", {}) and s["manualRes"][k] != total:
                return False
        return True

    for k in matching:
        if verified(rows[k]):
            return flags[k], rows[k]
    if "base" in matching:
        return {}, original
    pure = [k for k in matching if k.isdigit()]
    if len(pure) == 1:
        return flags[pure[0]], rows[pure[0]]
    return {}, original


def with_live_links(xml, groups):
    """Replace only matching reservation groups in a separate what-if, never the target tree."""
    import p2f_pob_calc as pc

    links = reservation(groups)
    if not links:
        return None
    root = ET.fromstring(xml)
    skills = root.find("Skills")
    if skills is None:
        return None
    active = next(
        (x for x in skills.findall("SkillSet") if x.get("id") == skills.get("activeSkillSet", "1")), skills
    )
    names = pc._load_skill_cn_to_en()
    index = pc.get_pob2_gem_and_skill_index()["gems"]
    for name, _ in links:
        matches = [g for g in groups if g.get("main") == name]
        targets = [
            g
            for g in active.findall("Skill")
            if g.get("enabled") != "false"
            and g.get("set1") != "false"
            and g.find("Gem") is not None
            and g.find("Gem").get("nameSpec") == names.get(name, name)
        ]
        if len(matches) != 1 or len(targets) != 1:
            return None
        target, source = targets[0], matches[0]
        if not str(source.get("level", "")).isdigit():
            return None
        target.find("Gem").set("level", str(source["level"]))
        target.find("Gem").set("quality", str(source.get("quality") or 0))
        for gem in target.findall("Gem")[1:]:
            if "Support" not in gem.get("skillId", ""):
                return None
            target.remove(gem)
        for label in source.get("supports", []):
            rec = index.get(names.get(label, label).casefold())
            if not rec or "Support" not in rec["skillId"]:
                return None
            ET.SubElement(
                target,
                "Gem",
                nameSpec=rec["name"],
                skillId=rec["skillId"],
                gemId=rec["gemId"],
                variantId=rec["variantId"],
                level="1",
                quality="0",
                enabled="true",
            )
    return ET.tostring(root, encoding="unicode")
