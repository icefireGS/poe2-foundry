"""Bounded, order-local market exploration. Virtual items never enter the purchase pool."""

import copy
import itertools
import json
import re
import time
import xml.etree.ElementTree as ET

import p2f_affix_pools as pools
import p2f_affix_rules as rules
import p2f_purchase_evidence as evidence
import p2f_purchase_goals as goals
import p2f_stat_priorities as priorities
import p2f_weapon_sets as ws
from p2f_purchase_depth import HIGH, budget

DEF = {"armour": "ar", "es": "es", "evasion": "ev"}
RES = {"resists", "chaos_res", "str_stack", "dex_stack", "int_stack", "spirit", "mana"}
ARMOUR = ("头盔", "手套", "胸甲", "鞋子", "副手")
JEWELRY = ("左戒", "右戒", "项链")


def routes(entry, profile):
    slot = entry["slot"]
    stats = profile.get("item_stats") or {}
    deep = budget(profile) is HIGH
    caps = rules.limits(entry)
    named = pools.unique.special(entry.get("name"))
    if not stats or entry.get("weapon") or slot in ws.SWAPS or entry.get("swap_role"):
        return []
    if not named and str(entry.get("rarity") or "rare").lower() != "rare":
        return []

    def rank(i):
        r = stats[i]
        defensive = r["key"] in {*DEF, "life", "block", "deflect", *RES}
        aim = profile.get("goal")
        return r["weight"] * (
            1.3 if aim in ("offense", "defense") and defensive == (aim == "defense") else 1
        )

    ids = sorted(
        (
            i
            for i, r in stats.items()
            if r["weight"] > 0
            and not (
                not r.get("reason")
                and r["key"] in ("resists", "chaos_res")
                and any(
                    label in r["text"] and profile.get("res_caps", {}).get(k) == 0
                    for label, k in zip(
                        ("火焰", "冰霜", "闪电", "混沌"), ("fire", "cold", "light", "chaos")
                    )
                )
            )
        ),
        key=lambda i: (-rank(i), i),
    )
    out = {}

    def add(name, seq, boost=0, sort="", loose=False):
        seq = tuple(dict.fromkeys(seq))
        if not seq and not sort:
            return
        if not named and not rules.fits(seq, stats, caps):
            return
        key = (tuple(sorted(seq)), sort, loose)
        weight = sum(map(rank, seq)) / max(1, len(seq)) + boost
        if key not in out or out[key]["score"] < weight:
            out[key] = {
                "caps": caps,
                "name": name,
                "ids": seq,
                "sort": sort,
                "loose": loose,
                "score": weight,
            }

    if named:
        for sid in ids[:4]:
            add("暗金随机词缀", [sid])
        return list(out.values())

    def by(*keys):
        return [i for i in ids if stats[i]["key"] in keys]

    def pair(name, left, right, boost=0):
        for a, b in itertools.product(left[:5], right[:6]):
            if a != b and rules.fits([a, b], stats, caps):
                add(name, [a, b], boost)
                return

    dmg = [
        i
        for i in ids
        if stats[i]["key"] not in {*DEF, *RES, "life", "boots_ms", "block", "deflect"} and stats[i]["key"]
    ]
    tank = by("life", *DEF, "block", "deflect")
    need = [i for i in ids if stats[i].get("remaining") or stats[i].get("reason")]
    lv = [i for i in ids if str(stats[i]["key"]).startswith("plus_")]
    flat = [i for i in ids if str(stats[i]["key"]).startswith("flat_")]
    speed = by("attack_speed", "cast_speed")
    anchor = by("boots_ms") if slot == "鞋子" else lv
    if anchor:
        add("移速" if slot == "鞋子" else "技能等级", anchor[:1])
        pair("核心与生存", anchor, tank)
    pair("攻速点伤", speed, flat, 0.35)
    pair("点伤叠加", flat, flat)
    pair("暴击组合", by("crit_chance"), by("crit_multi"))
    pair("攻防混合", dmg, tank, 0.25)
    pair("资源与生存", by("spirit", "mana"), tank)
    pair("属性抗性", by(*RES), by(*RES))
    pair("防御组合", tank, tank)
    if need:
        add("需求补齐", need[:1], 2)
        pair("需求组合", need, ids, 1)
    if slot in ARMOUR:
        for k in sorted(DEF, key=lambda k: -profile.get("stat_weights", {}).get(k, 0)):
            if by(k) or profile.get("stat_weights", {}).get(k, 0) > 0:
                add("防御面板", [], 1.8 + min(1, profile.get("stat_weights", {}).get(k, 0)), DEF[k])
    if slot == "主手武器":
        pair("物理复合", by("flat_phys"), by("inc_phys"))
        for metric in ("pdps", "dps", "edps", "aps", "crit"):
            if by(
                *{
                    "crit": ("crit_chance", "crit_multi"),
                    "aps": ("attack_speed",),
                    "pdps": ("flat_phys", "inc_phys"),
                    "edps": ("flat_fire", "flat_light", "flat_cold"),
                    "dps": ("attack_speed", "flat_phys", "flat_fire", "flat_light", "flat_cold"),
                }[metric]
            ):
                add("武器面板", [], 2, metric)
    # Test legal singles before expanding the most promising pairs.
    for a, b in itertools.islice(
        (
            (a, b)
            for a, b in itertools.combinations(ids[: 14 if deep else 8], 2)
            if rules.fits([a, b], stats, caps)
        ),
        10 if deep else 3,
    ):
        add("高权重组合", [a, b])
    for sid in ids[: 10 if deep else 5]:
        add("核心单词缀", [sid])
    if ids:
        add("宽松探索", ids[:1], -0.3, loose=True)
        if "珠宝" not in slot and "jewel" not in slot.lower():
            add("高阶核心与空位", ids[:1], 0.05, sort="price")
    return sorted(out.values(), key=lambda r: -r["score"])


def mod(row):
    import p2f_pob_calc as pc

    text = re.sub(r"\((\d+)[—–-](\d+)\)", lambda m: str((int(m[1]) + int(m[2])) // 2), row["text"])
    key = row["key"]
    val = round(row.get("roll") or 0)
    if not val or re.search(r"每|条件|击败|近期|期间|若|时|[\n]", text):
        return
    if key in DEF:
        label = {"armour": "Armour", "es": "Energy Shield", "evasion": "Evasion Rating"}[key]
        return f"{val}% increased {label}" if "%" in text else f"+{val} to {label}"
    line = pc._cn_mod_to_pob_en(text)
    if line:
        return line
    sample = priorities.PROBES.get(key)
    if sample and not key.startswith("flat_") and ("%" in sample) == ("%" in text):
        return re.sub(r"\d+", str(val), sample, count=1)


def template(xml, slot):
    """Keep the original base/implicits and swap out all explicits on a disposable rare."""
    import p2f_purchase_panel as panel

    root = ET.fromstring(xml)
    if root.find("Items") is None:
        return
    active = ws.container(root.find("Items"))
    target = next(
        (s.get("itemId") for s in active.findall("Slot") if s.get("name") == panel.SLOTS.get(slot)), None
    )
    if match := re.search(r"珠宝\(孔(\d+)\)", slot):
        import p2f_tree_optimizer as tree

        if root.find("Tree/Spec") is None:
            return
        target = next(
            (
                v.get("itemId")
                for v in tree.spec_of(root).findall("Sockets/Socket")
                if v.get("nodeId") == match[1]
            ),
            None,
        )
    elif slot == "珠宝(武器宝石孔)":
        target = next(
            (s.get("itemId") for s in active.findall("Slot") if s.get("name") == "Weapon 1 Jewel Socket 1"),
            None,
        )
    if not target:
        return
    item = root.find(f"./Items/Item[@id='{target}']")
    if item is None or not item.text or not item.text.strip().upper().startswith("RARITY: RARE"):
        return
    lines = item.text.strip().splitlines()
    for i, line in enumerate(lines):
        if match := re.fullmatch(r"Implicits: (\d+)", line.strip()):
            prefix = lines[: i + 1 + int(match[1])]
            item.text = "\n".join(prefix + ["__P2F_PROBE__"])
            return ET.tostring(root, encoding="unicode")


def measure(plans, xml, goal, cap, state):
    if not plans or not isinstance(xml, str) or "<Build" not in xml:
        return
    from xml.sax.saxutils import escape

    checks = {}
    for slot, (rows, stats) in plans.items():
        if not rows or not any(r["ids"] for r in rows):
            continue
        source = template(xml, slot)
        if not source or all(r["name"] == "暗金随机词缀" for r in rows):
            continue
        options = []
        for r in rows:
            if r["sort"] or r["loose"]:
                continue
            lines = [mod(stats[i]) for i in r["ids"]]
            if all(lines):
                options.append((r, lines))
        if options:
            checks[slot] = (source, options)
    if not checks:
        return
    effort = budget(state.get("profile"))
    scenarios, probes = [], []

    def trial(slot, r, lines, tag="gain"):
        token = "route" + str(len(scenarios))
        scenarios.append(
            {"id": token, "xml": checks[slot][0].replace("__P2F_PROBE__", escape("\n".join(lines)))}
        )
        probes.append((slot, r, tag, token))

    for slot, (_, opts) in checks.items():
        trial(slot, None, [])
        singles = [o for o in opts if len(o[1]) == 1]
        pairs = [o for o in opts if len(o[1]) > 1]
        for r, lines in singles[: effort.probes] + pairs[: effort.probes]:
            trial(slot, r, lines)

    def run():
        if not scenarios:
            return
        res = evidence.batch(xml, scenarios, timeout_sec=effort.probe_seconds)
        data = res.get("batch", {}) if res.get("ok") else {}
        for slot, r, tag, token in probes:
            if r is None:
                controls[slot] = data.get(token, {})
                continue
            delta = evidence.gain(controls.get(slot, {}), data.get(token, {}))
            if delta is None:
                continue
            d, e = delta
            net = evidence.net(d, e, 0, {"goal": goal})
            if tag in r and evidence.net(*r[tag], 0, {"goal": goal}) >= net:
                continue
            r[tag] = [round(d, 2), round(e, 2)]
            if tag == "gain":
                r["score"] += max(-1, min(2, net / 6))
            else:
                bonus = max(0, min(0.4, (net - evidence.net(*r["gain"], 0, {"goal": goal})) / 6))
                r["score"] += max(0, bonus - r.get("finish_bonus", 0))
                r["finish_bonus"] = max(bonus, r.get("finish_bonus", 0))
        scenarios.clear()
        probes.clear()

    controls = {}
    run()
    for slot, (_, opts) in checks.items():
        measured = [(r, ls) for r, ls in opts if r.get("gain")]
        if not measured:
            continue
        remaining = 3 if effort is HIGH else 1
        expanded = set()
        winner, lines = max(measured, key=lambda v: v[0]["score"])
        rows, stats = plans[slot]
        for r, ls in opts:
            ids = tuple(dict.fromkeys(winner["ids"] + r["ids"]))
            if len(ids) != len(winner["ids"]) + 1 or not rules.fits(ids, stats, winner["caps"]):
                continue
            if frozenset(ids) in expanded or any(set(x["ids"]) == set(ids) and x.get("gain") for x in rows):
                continue
            combo = {
                "name": "优胜扩展",
                "ids": ids,
                "sort": "",
                "loose": False,
                "score": winner["score"] * 0.8,
            }
            existing = next(
                (x for x in rows if set(x["ids"]) == set(ids) and not x["loose"] and not x["sort"]), None
            )
            if existing:
                combo = existing
            else:
                rows.append(combo)
            trial(slot, combo, [mod(stats[i]) for i in ids])
            expanded.add(frozenset(ids))
            remaining -= 1
            if not remaining:
                break
        if slot in JEWELRY:
            import p2f_anoint as oils
            import p2f_finishing as finish

            life = next(
                ((r, ls) for r, ls in measured if any(stats[i]["key"] == "life" for i in r["ids"])), None
            )
            if life and state.get("allow_finishing", True) and goal not in ("cost", "value"):
                r, ls = life
                item = {
                    "name": "试算",
                    "rarity": "rare",
                    "corrupted": False,
                    "props": [],
                    "mods": [
                        f"+{round(stats[i]['roll'])} 生命上限"
                        for i in r["ids"]
                        if stats[i]["key"] == "life"
                    ],
                }
                recipe = finish.recipe(slot, item, finish.market())
                if recipe and (cap is None or recipe["cost"] <= cap * 10):
                    trial(slot, r, ls + [recipe["line"]], "catalyst")
            if slot == "项链" and state.get("allow_anoint", True) and goal not in ("cost", "value"):
                seed = (state.get("tree_context") or {}).get("seed") or {"node_ids": []}
                ctx = dict(
                    state, xml=xml, tree_context=state.get("tree_context") or {}, oil_market=oils.prices()
                )
                for oil in oils.shortlist(ctx, seed, cap * 10 if cap is not None else float("inf"))[
                    : effort.probes
                ]:
                    trial(slot, winner, lines + [oils.line(oil)], "oil")
    run()


def budget_route(raw, slot, stats, worn, remaining, cap, gains):
    """Pair a measured benefit with a different affix family on a low-cost rare."""
    if not cap or cap <= 0:
        return None
    from p2f_staged_purchase import spirit

    by_key = {row["key"]: sid for sid, row in stats.items()
              if sid.startswith("explicit.") and row.get("roll", 0) > 0 and row.get("key")}
    minima = {}
    sort = ""
    def add(key, minimum):
        if key in by_key:
            sid = by_key[key]
            minima[sid] = min(int(stats[sid]["roll"]), max(1, int(minimum)))
    if slot == "胸甲":
        need = max(0, spirit(worn) - (remaining or 0))
        if need:
            add("spirit", min(50, need))
        add("life", 80)
        sort = DEF[max(DEF, key=lambda k: gains.get(k, {}).get("ehp", 0))]
    elif slot in ("左戒", "右戒", "手套"):
        axes = ("attack_speed", "cast_speed") if slot == "手套" else (
            "flat_phys", "flat_cold", "flat_fire", "flat_light", "cast_speed")
        choices = [k for k in axes if k in by_key and gains.get(k, {}).get("dps", 0) > 0]
        if not choices:
            return None
        key = max(choices, key=lambda k: gains[k]["dps"])
        add(key, .75 * stats[by_key[key]]["roll"])
        add("life", 65)
    else:
        return None
    if not minima:
        return None
    req = query(raw, dict(name="低预算互补", ids=list(minima), minimums=minima, sort=sort),
                stats, cap)
    price = req["query"]["filters"]["trade_filters"]["filters"]["price"]
    if price.get("option") not in (None, "exalted") or (price.get("min") or 0) > cap:
        return None
    price["max"] = min(price.get("max") or cap, cap)
    return req


def coverage_queries(raw, stats):
    """Probe two distinct suffixes per item, only using local pool IDs."""
    elements = {"火焰抗性", "冰霜抗性", "闪电抗性"}
    resist = {
        v["text"].split()[0]: k
        for k, v in stats.items()
        if v["key"] == "resists"
        and v["text"].strip()
        and v["text"].split()[0] in elements
    }
    attributes = {
        v["key"]: k
        for k, v in stats.items()
        if v["key"] in {"str_stack", "dex_stack", "int_stack"}
    }

    def group(pool, count, minimum):
        return {
            "type": "count",
            "value": {"min": count},
            "filters": [
                {"id": key, "value": {"min": minimum}} for key in sorted(pool.values())
            ],
        }

    if len(resist) >= 2:
        yield dict(raw, query=dict(raw["query"], stats=[group(resist, 2, 30)]))
    if resist and attributes:
        yield dict(
            raw,
            query=dict(
                raw["query"], stats=[group(resist, 1, 25), group(attributes, 1, 23)]
            ),
        )


def coverage_routes(s):
    """Keep the original category, level and budget filters. Only vary automatic rare stats."""
    routes = []
    for i, b in enumerate(s["bundles"]):
        slot, entry, payload = b["slot"], b["entry"], b.get("query")
        if (b["lock"] is not None or not payload or not payload.get("query")
                or str(entry.get("rarity", "")).lower() != "rare"
                or slot not in ("左戒", "右戒", "项链", "腰带", "头盔", "手套", "鞋子", "胸甲")):
            continue
        stats = pools.for_item(s["profile"], entry, slot).get("item_stats", {})
        for stage, query in enumerate(coverage_queries(payload, stats)):
            routes.append((stage, len(b["options"]), i, query))
    # Interleave both families so a short deadline still tests attribute coverage.
    families = [[r for r in sorted(routes) if r[0] == stage] for stage in (0, 1)]
    for pair in itertools.zip_longest(*families):
        for route in pair:
            if route:
                yield route[2], route[3]


def probe_order(offers):
    """Reserve distinct native probes for original and replacement searches."""
    regular, focused = [], []
    for key, item in offers:
        (focused if item.get("replacement_probe") else regular).append((key, item))

    def ranked(group):
        return sorted(group, key=lambda pair: -pair[1].get("quality", 0))

    return ranked(regular), ranked(focused)


def continuity_routes(entry, stats, worn, profile):
    """Preserve hard-to-replace mechanics while looking for an extra productive roll."""
    slot = entry["slot"]
    if (
        not worn
        or not stats
        or slot not in ("鞋子", "左戒", "右戒")
        or str(entry.get("rarity", "rare")).lower() != "rare"
        or entry.get("swap_role")
    ):
        return []
    mods = [
        re.sub(r"^(?:\[[^\]]+\]\s*)+", "", str(m)).strip()
        for m in worn.get("mods", [])
        if not str(m).startswith(("[符文]", "Rune:"))
    ]

    def amount(pattern):
        return max(
            (
                int(next(x for x in m.groups() if x))
                for line in mods
                if (m := re.fullmatch(pattern, line, re.IGNORECASE))
            ),
            default=0,
        )

    caps = rules.limits(entry)
    pool = {r["key"]: sid for sid, r in stats.items() if r.get("key") and sid.startswith("explicit.")}
    results = []

    def add(pairs, sort=""):
        values = {}
        for key, value in pairs:
            sid = pool.get(key)
            if not sid or not rules.fits([*values, sid], stats, caps):
                return
            values[sid] = value
        results.append(
            {
                "name": "保留功能再提升",
                "ids": tuple(values),
                "minimums": values,
                "score": 3,
                "caps": caps,
                "sort": sort,
                "loose": False,
            }
        )

    if slot == "鞋子":
        speed = amount(r"(?:移动速度提高\s*(\d+)%|(\d+)% increased Movement Speed)")
        armour = amount(
            r"\+?(\d+)%\s*(?:的护甲同样作用于元素伤害|of Armour also applies to Elemental Damage)"
        )
        if speed and armour and profile.get("stat_weights", {}).get("armour_to_ele", 0) > 0:
            pair = [("boots_ms", speed), ("armour_to_ele", armour)]
            add(pair, "ar")
            add(pair + [("life", 90)])
        return results

    life = amount(r"\+(\d+)\s*(?:to maximum Life|生命上限)")
    anchors = [("life", life)] if life else []
    for cn, en in (("生命", "Life"), ("魔力", "Mana")):
        if not any(
            re.fullmatch(
                rf"(?:Leech [\d.]+% of Physical Attack Damage as {en}|物理攻击伤害的\s*[\d.]+%\s*转化为{cn}偷取)",
                m,
                re.IGNORECASE,
            )
            for m in mods
        ):
            continue
        sid = next(
            (
                i
                for i, r in stats.items()
                if i.startswith("explicit.")
                and r["text"].startswith("物理攻击伤害的")
                and r["text"].endswith(cn + "偷取")
            ),
            None,
        )
        if not sid:
            return []
        pool[en] = sid
        anchors.append((en, 1))
    has_leech = len(anchors) > int(bool(life))
    attrs = [
        (key + "_stack", int(worn["own"][key]))
        for key in ("str", "dex", "int")
        if (worn.get("own") or {}).get(key, 0) > 0 and key + "_stack" in pool
    ]
    gains = (profile.get("marginal") or {}).get("gains", {})

    def value(key):
        row = stats[pool[key]]
        if key in gains:
            return gains[key]["dps"] * min(3, row.get("roll", 0) / (100 if key == "accuracy" else 12.5))
        return row.get("weight", 0)

    keys = sorted(
        (k for k in pool if (k.startswith("flat_") or k == "accuracy") and value(k) > 0),
        key=value,
        reverse=True,
    )
    own = worn.get("own") or {}
    if not has_leech:
        # The reference may use a unique ring. Retain a rare buyer's strongest
        # resistance and search a second damage roll as a cheaper alternative.
        if not any(re.search(r"Adds .*damage to attacks|攻击附加", m, re.IGNORECASE) for m in mods):
            return []
        damage = [k for k in keys if k.startswith("flat_") and stats[pool[k]].get("roll")]
        if not damage:
            return []
        pairs = [(k, max(1, int(stats[pool[k]]["roll"] * 0.7))) for k in damage[:2]]
        for k, label in (("fire", "火焰"), ("cold", "冰霜"), ("light", "闪电"), ("chaos", "混沌")):
            sid = next(
                (
                    i
                    for i, r in stats.items()
                    if i.startswith("explicit.") and r["text"].startswith(label + "抗性") and r.get("roll")
                ),
                None,
            )
            if sid and own.get(k, 0) > 0:
                pool[k] = sid
        defence = [
            (k, min(int(own[k]), int(stats[pool[k]]["roll"])))
            for k in ("fire", "cold", "light", "chaos")
            if k in pool and own.get(k, 0) > 0
        ]
        defence.sort(key=lambda x: -x[1])
        if defence:
            add(anchors + pairs + defence[:1])
            add(anchors + pairs[:1] + defence[:2])
        if len(pairs) == 2:
            add(anchors + pairs)
        return results
    chaos = int(own.get("chaos", 0))
    if chaos > 0 and "chaos_res" in pool and keys:
        # A base implicit can supply part of the chaos floor. Keep the leech and life
        # requirements, then ask Trade2 for the combined amount, not one suffix.
        for key in keys[:2]:
            size = len(results)
            add(anchors + attrs + [(key, max(1, int(stats[pool[key]]["roll"] * 0.6)))])
            if len(results) > size:
                results[-1]["totals"] = {"pseudo.pseudo_total_chaos_resistance": chaos}
        key = keys[0]
        add(
            anchors
            + attrs
            + [("chaos_res", min(chaos, 25)), (key, max(1, int(stats[pool[key]]["roll"] * 0.6)))]
        )
        # A little less flat life can be recovered by a second slot. Keep the
        # functional suffix and chaos floor in the fallback query.
        add(
            [p for p in anchors if p[0] != "life"]
            + [("chaos_res", min(chaos, 25)), (key, max(1, int(stats[pool[key]]["roll"] * 0.65)))]
        )
    for key in keys[:2]:
        roll = stats[pool[key]].get("roll") or 1
        extra = [(key, max(1, int(roll * 0.6)))]
        add(anchors + attrs + extra)
    if attrs:
        add(anchors + attrs)
    # Keep a relaxed search inside the low-depth three-query allowance.
    if len(results) > 3 and results[0].get("totals"):
        fallback = next(
            (r for r in results if not r.get("totals") and pool["chaos_res"] not in r["ids"]), None
        )
        if fallback and results.index(fallback) >= 3:
            results.remove(fallback)
            results.insert(2, fallback)
    return results


def replacement_route(entry, stats, worn, totals, floors, goal):
    """One soft search per rare slot. Other searches can still compensate across slots."""
    slot = entry["slot"]
    if (
        not worn
        or not stats
        or slot not in (*ARMOUR, *JEWELRY, "腰带")
        or str(entry.get("rarity") or "rare").lower() != "rare"
        or entry.get("weapon")
        or entry.get("swap_role")
        or pools.unique.special(entry.get("name"))
    ):
        return None
    limits = rules.limits(entry)
    mods = [
        re.sub(r"^(?:\[[^\]]+\]\s*)+", "", str(m)).strip()
        for m in worn.get("mods", [])
        if not str(m).startswith(("[符文]", "Rune:"))
    ]
    anchors = {}
    for line in mods:
        for key, pattern in (
            ("boots_ms", r"(?:(\d+)% increased Movement Speed|移动速度提高\s*(\d+)%)"),
            ("spirit", r"\+(\d+)\s*(?:to Spirit|精魂)"),
            ("life", r"\+(\d+)\s*(?:to maximum Life|生命上限)"),
        ):
            match = re.fullmatch(pattern, line, re.IGNORECASE)
            if match:
                anchors[key] = max(anchors.get(key, 0), int(match[1] or match[2]))
        for key, cn, en in (
            ("melee", "近战", "Melee"),
            ("proj", "投射物", "Projectile"),
            ("spell", "法术", "Spell"),
            ("minion", "召唤生物", "Minion"),
        ):
            match = re.fullmatch(
                rf"(?:\+(\d+) to Level of all {en} Skills|所有{cn}技能等级\s*\+(\d+))", line, re.IGNORECASE
            )
            if match:
                anchors[f"plus_{key}_lv"] = int(match[1] or match[2])
    own = worn.get("own") or {}
    choices = []
    for sid, row in stats.items():
        key = row.get("key") or ""
        roll = int(row.get("roll") or 0)
        if not roll:
            continue
        weight = row.get("weight") or 0
        if row.get("remaining"):
            choices.append((12, sid, row.get("minimum") or max(1, int(roll * 0.55))))
        if key in anchors and (key in ("boots_ms", "spirit", "life") or weight > 0):
            choices.append((4 if key == "life" else 10, sid, min(roll, anchors[key])))
        if key in ("resists", "chaos_res"):
            for k, name in zip(("fire", "cold", "light", "chaos"), ("火焰", "冰霜", "闪电", "混沌")):
                if not row["text"].startswith(name + "抗性") or totals.get(k) is None:
                    continue
                target = max(0 if k == "chaos" else 75, floors.get(k, 0))
                missing = target - totals[k]
                gap = missing + own.get(k, 0)
                if gap > 0:
                    choices.append(
                        (
                            6 + min(2, gap / roll) + (1 if missing > 0 else 0),
                            sid,
                            min(roll, max(1, round(gap))),
                        )
                    )
        elif weight > 0 and key and key not in RES and key not in anchors:
            defensive = key in DEF or key in ("life", "block", "deflect")
            boost = 1.3 if goal in ("offense", "defense") and (goal == "defense") == defensive else 1
            choices.append((min(3.9, weight * boost), sid, max(1, int(roll * 0.72))))
    selected = {}
    if not choices or max(choices)[0] < 4:
        return None
    for score, sid, minimum in sorted(choices, reverse=True):
        if sid not in selected and rules.fits([*selected, sid], stats, limits):
            selected[sid] = minimum
        if len(selected) == 3:
            break
    if selected:
        return {
            "name": "现穿与缺口",
            "ids": tuple(selected),
            "minimums": selected,
            "loose": False,
            "score": max(choices)[0],
            "sort": "",
            "caps": limits,
        }


def ring_damage_route(entry, stats, worn, totals, floors, rates, cap):
    """Price flat attack damage with the residual resistances after affordable rune upgrades."""
    from p2f_purchase_solver import rune_choices, RUNE

    slot = entry["slot"]
    if slot not in ("左戒","右戒") or not worn.get(slot) or str(entry.get("rarity") or "rare").lower() != "rare":
        return None
    if entry.get("swap_role") or pools.unique.special(entry.get("name")):
        return None
    damage = [(v["weight"], sid, v["roll"]) for sid,v in stats.items()
              if sid.startswith("explicit.") and str(v.get("key")).startswith("flat_")
              and v.get("weight", 0)>0 and v.get("roll")]
    if not damage:
        return None
    _, sid, roll = max(damage)
    limits = rules.limits(entry)
    selected = {sid: max(1, round(roll * 0.8))}
    own = worn[slot].get("own") or {}
    gaps = {k:max(0, own.get(k,0) + max(floors.get(k,0),75) - totals.get(k,75))
            for k in ("fire","cold","light")}
    reserve = 0
    for part in ("鞋子","胸甲","头盔","手套"):
        for old in rune_choices(part, worn.get(part) or {}, rates):
            k = old["stat"]
            if not gaps.get(k):
                continue
            options = [(amount-old["amount"], rates[code]) for key,code,_,amount,_ in RUNE
                       if k == key and amount > old["amount"] and (rates.get(code) or 0)>0
                       and (cap is None or reserve+rates[code] < cap)]
            if options:
                gain, cost = max(options)
                gaps[k] = max(0, gaps[k]-gain)
                reserve += cost
    if not reserve:
        return None
    for k, label in (("cold","冰霜"),("light","闪电"),("fire","火焰")):
        if not gaps[k]:
            continue
        for sid, row in stats.items():
            if (sid.startswith("explicit.") and row.get("text","").startswith(label+"抗性")
                    and row.get("roll") and rules.fits([*selected,sid],stats,limits)):
                selected[sid] = min(int(row["roll"]), max(1, int(gaps[k])))
                break
    return dict(name="需求·换符文补抗与高点伤", ids=tuple(selected), minimums=selected,
                reserve=reserve, sort="", loose=False, score=10, caps=limits)


def prepare(entries, profile, xml, cap, state=None):
    entries = list(entries)
    standard = {}
    if budget(profile) is HIGH:
        low = dict(profile, search_depth="low")
        standard = prepare(entries, low, xml, cap, dict(state or {}, profile=low))
    plans = {}
    ctx = state or {}
    worn = dict(ctx.get("worn") or {})
    for b in ctx.get("bundles", []):
        if b.get("options"):
            worn[b["slot"]] = b["options"].get("")
    totals = dict(ctx.get("base") or {})
    for b in ctx.get("bundles", []):
        if b.get("lock"):
            for k, v in b["options"][b["lock"]].get("delta", {}).items():
                totals[k] = totals.get(k, 0) + v
    import p2f_joint_search as joint
    available = joint.resources(ctx, worn, totals, cap)
    for e in entries:
        slot = e["slot"]
        local = pools.for_item(profile, e, slot)
        rows = routes(e, local)
        extra = replacement_route(
            e, local.get("item_stats"), worn.get(slot), totals, ctx.get("floors", {}), profile.get("goal")
        )
        if extra:
            if available[2] and not joint.free_holes(slot, worn.get(slot) or {}):
                reduced = replacement_route(e, local.get("item_stats"), worn.get(slot), available[0],
                                             ctx.get("floors", {}), profile.get("goal"))
                if reduced and reduced["minimums"] != extra["minimums"]:
                    rows.insert(0, dict(reduced, name="需求·符文分摊"))
            rows.insert(0, extra)
        if profile.get("goal") in ("offense","balanced","value"):
            ring = ring_damage_route(e, local.get("item_stats") or {}, worn, totals,
                                     ctx.get("floors") or {}, ctx.get("rates") or {}, cap)
            if ring:
                rows.insert(0, ring)
                if budget(profile) is HIGH:
                    for key, factor in (("life", .62), ("accuracy", .39), ("attack_speed", .63)):
                        for sid, row in local["item_stats"].items():
                            if (row.get("key") == key and row.get("weight", 0) > 0 and row.get("roll")
                                    and sid.startswith("explicit.") and rules.fits([*ring["ids"],sid],local["item_stats"],ring["caps"])):
                                rows.append(dict(ring, name=ring["name"]+" · "+key,
                                                 ids=ring["ids"]+(sid,),
                                                 minimums={**ring["minimums"],sid:round(row["roll"]*factor)}))
                                break
        attr = joint.free_route(e, local.get("item_stats") or {}, worn.get(slot), available)
        if attr:
            rows.insert(0,attr)
        reserve = available[2] + ctx.get("oil_reserve_ex", 0)
        if rows and cap and 0 < reserve < cap:
            # Preserve a full-budget query alongside a cheaper basket.
            rows.append(dict(rows[0], name="需求·预留加工预算", reserve=reserve))
        if rows:
            plans[slot] = (rows, local["item_stats"])
    warning = ""
    try:
        measure(plans, xml, profile.get("goal"), cap, state or {"profile": profile})
    except (ValueError, KeyError, IndexError, OSError, RuntimeError, ET.ParseError, TypeError) as exc:
        warning = type(exc).__name__
    # Distribute a bounded number of extra requests before sending the first query.
    n = len(plans)
    effort = budget(profile)
    allowance = min(effort.extra_queries, max(effort.single_slot, effort.per_slot * n))
    # Each slot keeps a guaranteed search. Spend surplus on productive or empty routes.
    shared = {"remaining": max(0, min(4, allowance - 2 * n)) if n > 2 else 0}
    allowance -= shared["remaining"]
    ordered = sorted(plans, key=lambda k: -max(r["score"] for r in plans[k][0]))
    result = {}
    for index, slot in enumerate(ordered):
        rows, stats = plans[slot]
        ordered_rows = sorted(rows, key=lambda r: -r["score"])
        first = []
        for match in (
            lambda r: r["name"] == "现穿与缺口",
            lambda r: r["name"] == "需求·换符文补抗与高点伤",
            lambda r: r["name"].endswith("· life"),
            lambda r: r["name"].endswith("· accuracy"),
            lambda r: r["name"].startswith("需求"),
            lambda r: True,
            lambda r: r["sort"] and r["sort"] != "price",
            lambda r: len(r["ids"]) >= 2,
            lambda r: r["name"] == "高阶核心与空位",
            lambda r: r["loose"],
        ):
            candidate = next((r for r in ordered_rows if match(r) and r not in first), None)
            if candidate:
                first.append(candidate)
        result[slot] = {
            "standard": standard.get(slot),
            "rows": first + [r for r in ordered_rows if r not in first],
            "stats": stats,
            "limit": min(effort.single_slot, allowance // n + int(index < allowance % n)),
            "shared": shared,
            "warning": warning,
        }
    return result


def query(base, route, stats, cap, factor=0.55):
    if cap and route.get("reserve", 0) < cap:
        cap -= route.get("reserve", 0)
    p = copy.deepcopy(base)
    q = p["query"]
    fs = []
    for sid in route["ids"]:
        r = stats[sid]
        f = {"id": sid}
        if sid in route.get("minimums", {}):
            f["value"] = {"min": max(route["minimums"][sid], r.get("minimum") or 0)}
        elif r.get("remaining") and r.get("minimum") is not None:
            f["value"] = {"min": r["minimum"]}
        elif not route["loose"] and r.get("roll", 0) >= 1 and r.get("key"):
            f["value"] = {"min": max(1, int(r["roll"] * factor))}
        fs.append(f)
    fs.extend({"id":sid,"value":{"min":amount}} for sid,amount in route.get("totals",{}).items())
    q["stats"] = [{"type": "and", "filters": fs}] if fs else []
    if route["name"] == "高阶核心与空位":
        # No trusted free-prefix filter on CN. Fetch uncorrupted high rolls; verify groups locally.
        misc = q.setdefault("filters", {}).setdefault("misc_filters", {}).setdefault("filters", {})
        misc.setdefault("corrupted", {"option": "false"})
        p["sort"] = {"price": "asc"}
    elif route["sort"]:
        p["sort"] = {route["sort"]: "desc"}
    if cap and cap > 0:
        trade = q.setdefault("filters", {}).setdefault("trade_filters", {}).setdefault("filters", {})
        if "price" not in trade:
            trade["price"] = {"max": round(cap, 2)}
        elif route.get("reserve") and trade["price"].get("option") in (None,"exalted"):
            price=trade["price"]
            if (price.get("min") or 0) <= cap:
                price["max"]=min(price.get("max") or cap, round(cap,2))
    return p


def explore(base, plan, fetch, cap, goal, unavailable, worn):
    """Only called for auto-generated filters. Never rewrite a targeted refill."""
    deep = plan if plan.get("standard") else None
    if deep:
        plan = deep["standard"]
    stats = plan["stats"]
    queue = [(r, 0.85 if r["name"] == "高阶核心与空位" else 0.55) for r in plan["rows"]]
    pool, used, history = {}, set(), []
    result = None
    best = initial = worn or 0
    upgrades = set()
    eligible = set()
    pending = [(None, 0)]
    covered = set()
    partial = False
    limit = plan["limit"]
    shared = plan.get("shared", {})
    while True:
        if not (pending or queue) or len(history) > limit:
            if not deep:
                break
            plan, deep = deep, None
            stats = plan["stats"]
            limit, shared = plan["limit"], plan.get("shared", {})
            queue = [(r, 0.85 if r["name"] == "高阶核心与空位" else 0.55) for r in plan["rows"]]
            if not queue or len(history) > limit:
                break
        route, factor = (pending or queue).pop(0)
        payload = query(base, route, stats, cap, factor) if route else base
        signature = json.dumps(payload, sort_keys=True)
        if signature in used:
            continue
        if used:
            time.sleep(1.1)
        used.add(signature)
        page = fetch(payload)
        if page.get("total") is None or "预估" in page.get("price_source", ""):
            if not result:
                return page
            partial = True
            break
        if result is None or (not result.get("listings") and page.get("listings")):
            result = page
        before = best
        added = valid = 0
        for o in page.get("listings", []):
            key = o.get("listing_id")
            if not key or key in unavailable:
                continue
            if key not in pool:
                pool[key] = dict(o, replacement_probe=True) if route and route.get("minimums") else o
                added += 1
            if (
                not o.get("wearable_lvl_ok", True)
                or o["price_ex"] <= 0
                or (cap is not None and o["price_ex"] > cap)
            ):
                continue
            valid += 1
            eligible.add(key)
            value = goals.utility(o, goal)
            if value > initial:
                upgrades.add(key)
            best = max(best, value)
        name = "原始查询"
        if route:
            axis = {
                "ar": "护甲",
                "ev": "闪避",
                "es": "能量护盾",
                "pdps": "物理 DPS",
                "edps": "元素 DPS",
                "dps": "总 DPS",
                "aps": "攻速",
                "crit": "暴击",
            }.get(route["sort"])
            name = route["name"] + ("·" + axis if axis else "")
            if route in plan["rows"]:
                covered.add((tuple(route["ids"]), route["sort"], route["loose"]))
        filters = (payload["query"].get("stats") or [{}])[0].get("filters", [])
        labels = [
            stats[f["id"]]["text"]
            + (" ≥" + str(f["value"]["min"]) if "min" in (f.get("value") or {}) else "")
            for f in filters
            if f.get("id") in stats
        ]
        history.append(
            {
                "name": name,
                "matched": page["total"],
                "added": added,
                "valid": valid,
                "delta": round(best - before, 2),
                "factor": factor,
                "filters": labels,
            }
        )
        if not route:
            continue
        if (
            len(history) == limit + 1
            and limit == plan["limit"]
            and shared.get("remaining", 0)
            and (not eligible or (added and best > before))
        ):
            shared["remaining"] -= 1
            limit += 1
        # Cheap crowded pages get a higher roll floor, empty/overpriced ones a softer one.
        # Duplicate pages relinquish their refinement to another family.
        if route.get("minimums"):
            if not valid and factor == .55 and len(route["ids"]) > 1:
                queue.insert(1, (dict(route, ids=route["ids"][:-1], name="保留现穿核心"), .42))
            continue
        if factor == 0.55 and route["ids"] and not route["loose"]:
            if not valid:
                # Prefer dropping the weakest affix to retrying an impossible intersection.
                if len(route["ids"]) > 1:
                    core = sorted(
                        route["ids"],
                        key=lambda i: (bool(stats[i].get("remaining")), stats[i]["weight"]),
                        reverse=True,
                    )[:-1]
                    queue.insert(1, (dict(route, ids=tuple(core), name="保留核心"), 0.42))
                else:
                    queue.insert(1, (route, 0.32))
            elif page["total"] > 10 and added:
                queue.insert(1 if best > before else 2, (route, 0.82))
            elif not added:
                queue = [(r, f) for r, f in queue if r["name"] != route["name"]]
    out = dict(result, listings=list(pool.values()), rounds=len(history))
    out["exploration"] = {
        "history": history,
        "covered": len(covered),
        "planned": len(covered | {(tuple(r["ids"]), r["sort"], r["loose"]) for r in plan["rows"]}),
        "eligible": len(eligible),
        "unique": len(pool),
        "upgrades": len(upgrades),
        "improvements": sum(h["delta"] > 0 for h in history),
        "per_query": round((best - initial) / len(history), 2),
        "partial": partial,
        "warning": plan["warning"],
        "trials": [
            {
                "name": r["name"],
                "gain": r["gain"],
                "oil": r.get("oil"),
                "catalyst": r.get("catalyst"),
                "mods": [stats[i]["text"] for i in r["ids"]],
            }
            for r in plan["rows"]
            if r.get("gain")
        ],
    }
    return out
