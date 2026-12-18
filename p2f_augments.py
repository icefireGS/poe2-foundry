"""Slot-aware, priced augments. Names crosswalk from https://poe2db.tw/cn/Augment.
Read slot effects and limits from the installed engine, never from display labels.
"""

import p2f_purchase_attributes as attributes
import p2f_purchase_evidence as evidence
import json
import math
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARMOUR = {"头盔": "helmet", "手套": "gloves", "胸甲": "body armour", "鞋子": "boots"}
CASTER = {"sceptre", "wand", "staff"}
SHIELD = {"tower shield", "buckler", "targe", "crest shield", "focus"}
ARMS = {"主手武器", "副手"}


@lru_cache(maxsize=1)
def bases():
    data = {}
    for line in (ROOT / "output/bases/poe2_bases.jsonl").read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        cat = row["category_slug"].replace("_", " ").lower().removesuffix("s")
        cat = {
            "stave": "staff",
            "quarterstave": "quarterstaff",
            "foci": "focus",
            "talismen": "talisman",
        }.get(cat, cat)
        if row["group"] in ("单手武器", "双手武器") or cat in SHIELD | CASTER:
            for key in ("name", "name_en"):
                if row.get(key):
                    data[row[key]] = cat
    return data


def kind(slot, o):
    if slot in ARMOUR:
        return ARMOUR[slot]
    if slot in ARMS:
        base = (
            o.get("live_base_type") or o.get("base_type") or re.split("[（(]", o["name"])[-1].rstrip(")）")
        )
        return bases().get(base, "")
    return ""


def jewel_only(o):
    """Bejewelled replaces the normal socket system, including undrilled sockets."""
    if o.get("socket_kind") == "jewel":
        return True
    names = " ".join(str(o.get(k) or "") for k in ("name", "live_display_name", "live_item_name"))
    if re.search(r"欧罗的贡品|Oro['’]s Sacrifice", names, re.I):
        return True
    return any(re.search("镶嵌宝石|Bejewelled", str(m), re.I)
               for key in ("mods", "implicitMods") for m in (o.get(key) or []))


def invalid_placements(s, plan):
    if not plan:
        return False
    reserved = {b["slot"] for b,k in zip(s.get("bundles", []), plan.get("ids", []))
                if jewel_only(b["options"].get(k, {}))}
    return any(x.get("slot") in reserved for field in ("placements", "runes")
               for x in plan.get(field, []))


def capacity(slot, o):
    if jewel_only(o) or o.get("name") == "空位" or o.get("mirrored"):
        return 0, 0
    if slot in ARMOUR or (slot in ARMS and kind(slot, o) in SHIELD):
        return o["holes"], o["free"]
    if slot not in ARMS or not (cat := kind(slot, o)):
        return 0, 0
    actual = o.get("sockets")
    if isinstance(actual, list):
        actual = len(actual)
    if actual is None:
        return 0, 0
    taken = len(o.get("socketed_items") or [])
    if o.get("rune_mods") and not taken:
        return 0, 0
    normal = 2 if cat.startswith("two hand") or cat in ("bow", "crossbow", "quarterstaff", "staff") else 1
    if o.get("corrupted") or o.get("sanctified"):
        normal = 0
    return max(0, max(actual, normal) - taken), max(0, actual - taken)


@lru_cache(maxsize=2)
def database(path, stamp):
    names = json.loads((ROOT / "p2f_augment_names.json").read_bytes())
    reverse = {en: cn for cn, en in names.items()}
    data = defaultdict(dict)
    for name, block in re.findall(
        r'^\t\["([^"]+)"\] = \{(.*?)^\t\},', path.read_text(encoding="utf8"), re.MULTILINE | re.DOTALL
    ):
        if name not in reverse:
            continue
        for slot, body in re.findall(
            r'^\t\t\["([^"]+)"\] = \{(.*?)^\t\t\},', block, re.MULTILINE | re.DOTALL
        ):
            props = dict(re.findall(r'^\t{4}(\w+) = "?([^",\n]+)', body, re.MULTILINE))
            lines = re.findall(r'^\t{4}"(.+)",', body, re.MULTILINE)
            if not lines:
                continue
            data[reverse[name]][slot] = dict(
                name=reverse[name],
                english=name,
                kind=props["type"],
                level=int(props.get("levelReq", 0)),
                limit=props.get("limitId", name) if props.get("limit") else "",
                unique=props.get("canSocketInUniqueItems") == "true",
                bound=props.get("isSocketBound") == "true",
                corrupted=props.get("canSocketInCorruptedSanctified") == "true",
                local=props.get("localMod") == "true",
                pob_line="\n".join(lines),
            )
    return dict(data)


def catalogue():
    import p2f_pob_calc as pc

    path = pc.POB2_DIR / "Data/ModRunes.lua"
    return database(path, path.stat().st_mtime_ns)


@lru_cache(maxsize=1)
def translations():
    result = {}
    with (ROOT / "output/poe2_mods.jsonl").open(encoding="utf8") as f:
        for line in f:
            if '"socketable"' not in line:
                continue
            row = json.loads(line)
            cat = (
                row["category_slug"]
                .split("_str")[0]
                .split("_int")[0]
                .split("_dex")[0]
                .lower()
                .replace("_", " ")
                .removesuffix("s")
            )
            cat = {
                "stave": "staff",
                "quarterstave": "quarterstaff",
                "glove": "gloves",
                "boot": "boots",
                "foci": "focus",
            }.get(cat, cat)
            result[row["name"], cat] = row["text"]
    return result


def market():
    import p2f_shopping_list as sl

    m = json.loads((Path(sl.P2V_ROOT) / "market_intelligence.json").read_bytes())
    quotes = m["crafting_materials_ex"]
    return {
        "time": m["economy"].get("board_datetime", ""),
        "prices": {
            n: quotes[n]
            for n in catalogue()
            if isinstance(quotes.get(n), (int, float)) and math.isfinite(quotes[n]) and quotes[n] > 0
        },
    }


def compatible(o, g):
    unique = str(o.get("rarity", "")).lower() in ("unique", "relic", "暗金")
    if unique and not g["unique"]:
        return False
    if (o.get("corrupted") or o.get("sanctified")) and not g["corrupted"]:
        return False
    for text in o.get("mods", []):
        if "只能镶嵌" in text or "can only socket" in text.lower():
            if not (
                ("灵核" in text and g["kind"] == "SoulCore") or ("符文" in text and g["kind"] == "Rune")
            ):
                return False
    return True


def candidate_rows(cat, level, prices):
    import p2f_shopping_list as sl

    generic = (
        "armour" if cat in SHIELD or cat in ARMOUR.values() else "caster" if cat in CASTER else "weapon"
    )
    for name, price in prices.items():
        entries = catalogue().get(name, {})
        g = entries.get(cat) or entries.get(generic)
        if not g or g["level"] > level or g["bound"] or g["kind"] == "CongealedMist":
            continue
        text = g["pob_line"]
        if re.search("destroys|corrupting|socketed into|corrupts|sanctifies", text, re.IGNORECASE):
            continue
        cn = translations().get((name, cat), text)
        st = sl._parse_mods_res_and_attrs(text.splitlines())
        # Only count unconditional, positive flat bonuses towards hard requirements.
        stats = (
            {k: v for k, v in st.items() if v > 0}
            if re.fullmatch(
                r"\+\d+%? to (?:all )?(?:Strength|Intelligence|Dexterity|Attributes|(?:Fire|Cold|Lightning|Chaos|Elemental) Resistances?)",
                text,
            )
            else {}
        )
        yield dict(g, effect=cn, cost=math.ceil(price * 10 - 1e-8), stats=stats, score=0)


def attach(xml, slot, lines):
    """Apply on the equipment itself, so local defences/weapon damage remain local."""
    import xml.etree.ElementTree as ET

    import p2f_purchase_panel as panel
    import p2f_weapon_sets as ws

    root = ET.fromstring(xml)
    items = root.find("Items")
    target = ws.container(items).find('Slot[@name="' + panel.SLOTS[slot] + '"]')
    if target is None:
        return None
    item = items.find('Item[@id="' + target.get("itemId", "0") + '"]')
    if item is None:
        return None
    item.text = (item.text or "").rstrip() + "\n" + lines + "\n"
    return ET.tostring(root, encoding="unicode")


def prepare(s, plan):
    import p2f_procurement_expert as pe
    import p2f_tree_optimizer as tree

    seed = (s.get("tree_context") or {}).get("seed") or {}
    if not seed.get("node_ids") or not s.get("xml") or s.get("jewels_only"):
        return {}
    if "augment_market" not in s:
        s["augment_market"] = market()
    prices = s["augment_market"]["prices"]
    if not prices:
        return {}
    xml = tree.variant(
        tree.locked_xml(dict(s, current=plan)),
        set(map(str, seed["node_ids"])),
        set(),
        attributes.layout(seed, plan),
    )
    trials = [{"id": "base", "xml": xml}]
    results = defaultdict(list)
    tests = {}
    weight = {"offense": 0.8, "defense": 0.2}.get(s.get("goal"), 0.5)
    types = set()
    for b, key in sorted(zip(s["bundles"], plan["ids"]), key=lambda row: row[0]["slot"] not in ARMS):
        slot = b["slot"]
        if slot not in ARMOUR and slot not in ARMS:
            continue
        if not any(capacity(slot, o)[0] or o.get("replaceable") for o in b["options"].values()):
            continue
        cat = kind(slot, b["options"][key]) or next(
            (kind(slot, o) for o in b["options"].values() if kind(slot, o)), ""
        )
        if not cat:
            continue
        types.add((slot, cat))
        pool = []
        for g in candidate_rows(cat, s["level"], prices):
            if g["cost"] > (s.get("budget") or math.inf):
                continue
            if g["stats"]:
                results[slot].append(g)
                continue
            if not any(
                kind(slot, o) == cat and compatible(o, g) and (capacity(slot, o)[0] or o.get("replaceable"))
                for o in b["options"].values()
            ):
                continue
            text = g["pob_line"]
            offense = pe._parse_offense_mods([g["effect"]], s["profile"])[0]
            if re.search(
                r"Attack Speed|Elemental Damage with Attacks|to Level of all|Cast Speed|Damage to Attacks|Critical Hit|Adds .* Damage|Damage with Hits",
                text,
            ):
                offense = max(offense, 20)
            if "Elemental Damage with Attacks" in text and s["profile"].get("is_attack"):
                offense += 30
            if "Attack Speed" in text and s["profile"].get("is_attack"):
                offense += 22
            defense = sum(
                float(x)
                for x in re.findall(
                    r"(\d+)%? (?:to maximum Life|increased maximum Life|increased Armour|increased Energy Shield|increased Block|of Armour also applies)",
                    text,
                )
            )
            if re.search(
                r"maximum .*Resistance|Damage taken as|Damage Reduction|increased maximum Energy Shield",
                text,
            ):
                defense += 35
            if offense or defense:
                pool.append((offense, defense, g))
        for axis, economy in ((0, False), (1, False), (0, True), (1, True)):
            ranking = sorted(
                (pair for pair in pool if pair[axis] > 0),
                key=lambda pair: pair[axis] / (pair[2]["cost"] ** 0.45 if economy else 1),
                reverse=True,
            )
            for _, _, g in ranking[: (3 if slot in ARMS else 2)]:
                sig = (g["pob_line"], slot if g["local"] else "")
                if sig not in tests:
                    if len(trials) > 24:
                        continue
                    changed = attach(xml, slot, g["pob_line"])
                    if not changed:
                        continue
                    trials.append(dict(id=str(len(trials)), xml=changed))
                    tests[sig] = (trials[-1]["id"], [])
                bucket = tests[sig][1]
                if (slot, g) not in bucket:
                    bucket.append((slot, g))
    measured = 0
    if tests:
        batch = evidence.batch(xml, trials, timeout_sec=24).get("batch") or {}
        base = batch.get("base") or {}
        for key, options in tests.values():
            row = batch.get(key) or {}
            if not all(v.get(k, 0) > 0 for v in (row, base) for k in ("dps_after", "ehp_after")) or row.get(
                "main_skill"
            ) != base.get("main_skill"):
                continue
            measured += 1
            d, e = [100 * (row[k] / base[k] - 1) for k in ("dps_after", "ehp_after")]
            score = weight * d + (1 - weight) * e
            if score <= 0 or (weight > 0.5 and e < 0) or (weight < 0.5 and d < 0):
                continue
            for slot, g in options:
                results[slot].append(dict(g, score=round(score * 3, 2), dps=round(d, 2), ehp=round(e, 2)))
    return {"rows": dict(results), "types": dict(types), "tested": measured, "attempted": len(tests)}


def joint(model, s, choices, stats, scores, prices, lp):
    """Integer quantities share a physical capacity with every other augment in the slot."""
    from p2f_purchase_solver import replacements
    plan = s["_augments"]
    limits = defaultdict(list)
    selected = []
    attrs = defaultdict(lambda: defaultdict(lp.LpAffineExpression))
    # Prepared rows already contain the item limits. Only consult PoB for other sockets.
    known = {g["name"]:g["limit"] for rows in plan["rows"].values() for g in rows}
    for i, available in choices.items():
        bundle = s["bundles"][i]
        slot = bundle["slot"]
        options = bundle["options"]
        for key, x in available.items():
            for name in options[key].get("socketed_items") or []:
                if name not in known:
                    try:
                        types = catalogue().get(name, {})
                    except FileNotFoundError:
                        types = {}
                    known[name] = next((v["limit"] for v in types.values() if v["limit"]), None)
                limit = known[name]
                if limit:
                    limits[limit].append(x)
        if slot not in plan["rows"]:
            continue
        cap = {key: capacity(slot, options[key])[0] for key in available}
        total = lp.lpSum(cap[k] * x for k, x in available.items())
        replace = {}
        for key, x in available.items():
            if jewel_only(options[key]):
                continue
            for pos, old in enumerate(replacements(options[key])):
                y = lp.LpVariable(f"over_{i}_{len(replace)}_{pos}", cat="Binary")
                model += y <= x
                replace.setdefault(key, []).append((y, old))
                stats[old["stat"]] -= y * old["amount"]
                scores.append(-(10 + min(80, old["loss"] / 10)) * y)
        quantities = []
        for g in plan["rows"][slot]:
            valid = [
                k
                for k in available
                if (cap[k] or k in replace)
                and kind(slot, options[k]) == plan["types"][slot]
                and compatible(options[k], g)
            ]
            if not valid:
                continue
            count = lp.LpVariable("aug_" + str(i) + "_" + str(len(quantities)), 0, 3, cat="Integer")
            quantities.append((count, g))
            model += count <= lp.lpSum(cap[k] * available[k] + lp.lpSum(y for y,_ in replace.get(k, [])) for k in valid)
            if g["limit"]:
                limits[g["limit"]].append(count)
            for stat, val in g["stats"].items():
                stats[stat] += val * count
                if stat in ("str", "int", "dex"):
                    attrs[slot][stat] += val * count
            prices.append(g["cost"] * count)
            scores.append(round(10 * g["score"]) * count)
        filled = lp.lpSum(q for q, g in quantities)
        replaced = lp.lpSum(y for group in replace.values() for y,_ in group)
        model += filled <= total + replaced
        model += filled >= replaced
        selected.append((i, quantities, replace))
    if s.get("_regen_sockets"):
        # One alternative explicitly budgets space for recovery. Percentage
        # regeneration is never treated as flat mana/s; PoB checks the result.
        model += lp.lpSum(q for _,items,_ in selected for q,g in items
                          if g.get("regen_control")) >= s["_regen_sockets"]
    for group in limits.values():
        model += lp.lpSum(group) <= 1
    return selected, attrs


def materialize(s, selected, variables, gems, placements, removed):
    for i, quantities, replace in variables:
        key = selected[i]
        b = s["bundles"][i]
        o = b["options"][key]
        slot = b["slot"]
        _, free = capacity(slot, o)
        pending = [old for y,old in replace.get(key, []) if y.value() > 0.5]
        n = 0
        for variable, g in quantities:
            count = round(variable.value())
            if not count:
                continue
            gems.append(dict(g, slot=slot, cnt=count, cost_ex=count * g["cost"] / 10, augment=True))
            for _ in range(count):
                entry = dict(
                    slot=slot,
                    name=g["name"],
                    action="空孔" if n < free else "打孔",
                    effect=g["effect"],
                    unit=g["cost"],
                )
                if pending:
                    old = pending.pop(0)
                    entry.update(old, action="替换")
                    removed.append(f"-{old['amount']}% to {old['en']} Resistance")
                else:
                    n += 1
                placements.append(entry)
