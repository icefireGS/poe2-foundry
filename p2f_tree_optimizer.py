"""Compare connected, equal-cost trees on one frozen loadout in the local PoB2 engine."""

from __future__ import annotations

import p2f_purchase_attributes as attributes
import json
import math
import re
import time
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

import p2f_build_importer as bi
import p2f_affixes as affixes
import p2f_passive_policy as policy
import p2f_pob_calc as pc
import p2f_purchase_panel as panel
import p2f_resistance as resistance
import p2f_quest_panel as quests
import p2f_support_sets as supports
import p2f_weapon_sets as ws
from p2f_beam import beam, interleave
from p2f_search_budget import SearchBudget

ATTR = ("str", "dex", "int")
ROOT = Path(__file__).resolve().parent


def selected_gear(s):
    return [(b["slot"], b["options"][k]) for b, k in zip(s["bundles"], s["current"]["ids"])]


def socket_ids(s):
    return {
        m[1]
        for slot, o in selected_gear(s)
        if o["name"] != "空位" and "武器宝石孔" not in slot and (m := re.search(r"(?:孔|Socket\s*)(\d+)", slot, re.IGNORECASE))
    }


def snapshot(s, char):
    """Freeze planner inputs before a different import can replace the files."""
    if not s.get("xml") or not char.get("passive_tree"):
        return {}
    tree = char["passive_tree"]
    build = ET.fromstring(s["xml"]).find("Build")
    cls, asc_name = build.get("className", ""), build.get("ascendClassName", "")
    nodes = bi.passive_nodes_for_class(bi._load_local_passive_graph()["nodes"], cls or asc_name)
    ids = {str(x) for x in tree.get("node_ids", []) if str(x) in nodes}
    main = {i for i in ids if not nodes[i]["asc"] and nodes[i]["t"] != "职业起点"}
    if not main:
        return {}
    budget = bi._estimate_general_main_budget(s["level"], ids, len(main))["budget"]
    asc = min(8, int(tree.get("real_ascendancy_points", 8)))
    saved = {} if s.get("wegame_target") else (bi.get_saved_tree_sync_payload().get("ai_plan") or {})
    wanted = [str(i) for i in saved.get("node_ids", []) if str(i) in nodes]
    jewels = [i for i in sorted(main) if nodes[i].get("is_jewel_socket")]
    existing = list(char.get("jewels", []))
    bought = sorted({m[1] for b in s["bundles"] if "武器宝石孔" not in b["slot"] and (m := re.search(r"孔(\d+)", b["slot"]))})
    reviews = policy.current(s["xml"])
    target_ids = set(spec_of(ET.fromstring(s["xml"])).get("nodes", "").split(","))
    eligible = {
        i
        for i in set(wanted) | target_ids
        if i in nodes and policy.notable(nodes[i]) and not nodes[i]["asc"]
    }
    reviews = {
        k: ({i: r for i, r in report.items() if i in eligible} if isinstance(report, dict) else None)
        for k, report in reviews.items()
    }
    must = [
        i
        for i in eligible
        if all(
            (reviews.get(k) or {}).get(i, {}).get("kind") == "required" for k in ("mechanism", "passive")
        )
    ]
    locked = sorted(set(must + bought + (jewels if existing else [])))
    same_class = bool(
        cls and cls in saved.get("class_name", "") and asc_name in saved.get("ascendancy", "")
    )
    if (
        not wanted
        or saved.get("spent_main") != budget
        or saved.get("spent_asc", 9) > asc
        or not set(locked).issubset(wanted)
        or not same_class
    ):
        # Priority lists affect the seed, never the final lock set.
        if same_class:
            required = [i for i in wanted if nodes[i].get("is_keystone") or nodes[i]["t"] == "基石天赋"]
            locked = list(dict.fromkeys(required + locked))
        saved = bi.run_plan_passive_tree_for_budget(
            locked, budget_points=budget, asc_budget=asc, class_name=cls, ascendancy=asc_name, publish=False
        )
        missing = set(locked) - set(saved.get("node_ids", []))
        if missing:
            names = "、".join(nodes.get(i, {}).get("n") or i for i in sorted(missing))
            return {"error": "当前预算无法同时保留核心节点与珠宝孔，未覆盖原树。缺少：" + names}
    return {
        "seed": saved,
        "reviews": reviews,
        "current": sorted(main),
        "budget": budget,
        "asc_budget": asc,
        "jewels": existing,
        "jewel_ids": jewels,
        "weapon_sets": tree.get("weapon_set_nodes", {}),
    }


def graph_parts(s):
    ctx = s.get("tree_context") or {}
    seed = ctx.get("seed", {})
    if not seed.get("node_ids"):
        raise ValueError("缺少角色天赋快照或目标 PoB。请导入角色与目标 PoB 后生成采购计划。")
    g = bi._load_local_passive_graph().copy()
    g["nodes"] = bi.passive_nodes_for_class(g["nodes"], seed["class_name"])
    nodes = g["nodes"]
    start = next(
        (
            str(c["start"])
            for c in g["class_groups"]
            if any(seed["class_name"].split("(")[0] == name.split("(")[0] for name in c["names"])
        ),
        None,
    )
    ids = set(seed["node_ids"])
    main = {i for i in ids if i in nodes and not nodes[i]["asc"] and nodes[i]["t"] != "职业起点"}
    if (
        not start
        or len(main) != ctx["budget"]
        or seed["spent_asc"] > ctx["asc_budget"]
        or not connected(main, start, g["_adj"])
    ):
        raise ValueError("基准树不连通或与当前点数预算不一致，未覆盖原方案。")
    locked = socket_ids(s)
    if ctx["jewels"]:
        locked.update(ctx["jewel_ids"])
    if not locked <= main:
        raise ValueError("当前预算树未连到已锁定珠宝孔：" + "、".join(sorted(locked - main)))
    return g, start, main, ids - main


def connected(main, start, adj):
    seen, stack = {start}, [start]
    while stack:
        for nb in adj.get(stack.pop(), []):
            if nb in main and nb not in seen:
                seen.add(nb)
                stack.append(nb)
    return main <= seen


def swappable(node):
    return node.get("t") in ("小天赋", "核心天赋") and not any(
        node.get(k) for k in ("asc", "sp", "is_jewel_socket", "is_keystone")
    )


def neighbors(g, start, main, limit=24, locked=frozenset()):
    nodes, adj = g["nodes"], g["_adj"]
    removable = sorted(
        i for i in main if i not in locked and swappable(nodes[i]) and connected(main - {i}, start, adj)
    )
    boundary = {
        j
        for i in main | {start}
        for j in adj.get(i, [])
        if j != start and j not in main and j in nodes and swappable(nodes[j])
    }

    def priority(i):
        t = str(nodes[i]["s"])
        return (
            not re.search("生命|抗性|伤害|能量护盾|护甲|攻击速度|能力值", t),
            i,
        )

    candidates = sorted(boundary, key=priority)
    # Round robin avoids using the entire batch on the same branch.
    out = []
    for offset in range(len(removable)):
        for j, add in enumerate(candidates):
            drop = removable[(j + offset) % len(removable)]
            trial = main - {drop} | {add}
            if connected(trial, start, adj):
                out.append(trial)
                if len(out) >= limit:
                    return out
    return out


def branch_trials(g, start, main, locked, preferred, limit=14):
    """Pay for a whole new route by trimming connected leaves of the same cost."""
    from collections import deque

    adj, nodes = g["_adj"], g["nodes"]
    queue = deque((i, ()) for i in sorted(main | {start}))
    visited = main | {start}
    routes = []
    while queue:
        i, path = queue.popleft()
        if len(path) >= 6:
            continue
        for j in sorted(adj.get(i, ())):
            if j in visited or j not in nodes or not swappable(nodes[j]):
                continue
            visited.add(j)
            route = (*path, j)
            queue.append((j, route))
            if policy.notable(nodes[j]):
                routes.append(route)
    routes.sort(key=lambda route: (route[-1] not in preferred, len(route), route))

    def trim_cost(i):
        stats = " ".join(nodes[i].get("s", []))
        conditional = bool(re.search("贫血|近期.*击杀|满血|沉重晕眩", stats))
        return (not conditional, policy.notable(nodes[i]), i)

    result = []
    for route in routes:
        keep = main.union(route)
        for _ in route:
            leaves = sorted((i for i in keep & main - locked if swappable(nodes[i])), key=trim_cost)
            drop = next((i for i in leaves if connected(keep - {i}, start, adj)), None)
            if drop is None:
                break
            keep.remove(drop)
        if len(keep) == len(main):
            result.append(keep)
        if len(result) >= limit:
            break
    return result


CONDITIONS = {
    "常态": {},
    "敌人贫血": {"conditionEnemyLowLife": True},
    "近期击杀 1 名敌人": {"conditionKilledRecently": True, "multiplierKilledRecently": 1},
    "敌人重晕": {"conditionEnemyHeavyStunned": True, "conditionEnemyStunned": True},
}


def scenario_xml(xml, label):
    root = ET.fromstring(xml)
    config = root.find("Config")
    if config is None:
        config = ET.SubElement(root, "Config", activeConfigSet="1")
    cid = config.get("activeConfigSet", "1")
    cs = next((c for c in config.findall("ConfigSet") if c.get("id") == cid), None)
    if cs is None:
        cs = ET.SubElement(config, "ConfigSet", id=cid)
    reset = {
        "conditionEnemyFullLife",
        "conditionKilledLast3Seconds",
        "conditionStunnedEnemyRecently",
        "conditionHitsAlwaysHeavyStun",
        "conditionHitsAlwaysStun",
    }
    for flags in CONDITIONS.values():
        reset.update(flags)
    for val in list(cs.findall("Input")):
        if val.get("name") in reset:
            cs.remove(val)
    for k, v in CONDITIONS[label].items():
        field = "boolean" if isinstance(v, bool) else "number"
        ET.SubElement(cs, "Input", name=k, **{field: str(v).lower()})
    return ET.tostring(root, encoding="unicode")


def conditional_results(template, asc, base, best, group, skill, budget):
    if not group or not skill:
        return []
    tests = []
    for label in list(CONDITIONS)[1:]:
        for row in (base, best):
            xml = variant(row.get("template", template), row["ids"], asc, row["layout"])
            tests.append({"id": str(len(tests)), "xml": scenario_xml(xml, label)})
    baseline = variant(template, base["ids"], asc, base["layout"])
    requested = int(ET.fromstring(baseline).find("Build").get("mainSocketGroup") or group)
    result = budget.run(baseline, tests, main_skill_group=requested)
    if not result or result.get("main_skill_group") != group or result.get("main_skill") != skill:
        return []
    out = []
    for j, label in enumerate(list(CONDITIONS)[1:]):
        rows = [result["batch"].get(str(2 * j + k), {}) for k in range(2)]
        if all(r.get("dps_after", 0) > 0 for r in rows):
            before, after = [r.get("stats", {}).get("CombinedDPS", r["dps_after"]) for r in rows]
            out.append({"name": label, "before": before, "after": after})
    return out


def spec_of(root):
    tree = root.find("Tree")
    return tree.findall("Spec")[int(tree.get("activeSpec", "1")) - 1]


@lru_cache(maxsize=1)
def defence_bases():
    # Use the same local PoB2 base tables as the worker, without executing Lua here.
    out = {}
    for path in (pc.POB2_DIR / "Data" / "Bases").glob("*.lua"):
        for block in path.read_text(encoding="utf8", errors="replace").split("itemBases[")[1:]:
            name = re.search(r'name = "([^"]+)"', block)
            values = re.search(r"armour = \{([^}]*)\}", block)
            if name and values:
                out[name[1]] = {
                    key: int(value)
                    for key, value in re.findall(r"(Armour|Evasion|EnergyShield) = (\d+)", values[1])
                }
    return out


def locked_xml(s):
    """No target gear or target jewels may leak into the purchased configuration."""
    source = s["xml"]
    if s.get("confirmed_reservation"):
        from p2f_joint_search import apply_reservation
        source = apply_reservation(source, s["confirmed_reservation"])
    root = ET.fromstring(source)
    build = root.find("Build")
    quests.apply(root, s.get("questFlags"))
    build.set("level", str(s["level"]))
    build.set("characterLevelAutoMode", "false")
    items = root.find("Items")
    active = ws.container(items)
    active.set("weaponSet", "1")
    items.set("weaponSet", "1")
    slots = {el.get("name"): el for el in active.findall("Slot")}
    for el in slots.values():
        el.set("itemId", "0")
    spec = spec_of(root)
    if not ws.nodes(spec):
        for key, ids in s["tree_context"].get("weapon_sets", {}).items():
            if key in ("set1", "set2", "set3"):
                ET.SubElement(spec, "WeaponSet" + key[-1], nodes=",".join(map(str, ids)))
    for el in spec.findall("Sockets/Socket"):
        el.set("itemId", "0")
    mods = list(s.get("resCorrection", []))
    base_map = pc._load_base_cn_to_en()
    next_id = max([int(i.get("id", "0")) for i in items.findall("Item")] + [0]) + 1
    weapon_mods = {1: [], 2: []}
    for original_slot, o in selected_gear(s):
        if o["name"] == "空位":
            continue
        n = ws.hand_set(original_slot)
        slot = ws.HANDS[1][ws.HANDS[n].index(original_slot)] if n else original_slot
        if slot not in panel.SLOTS and "珠宝" not in slot:
            continue
        from p2f_native_unique import native
        unique = native(o, slot)
        lines = unique[2] if unique else panel.translated(o)
        finish = next((op for op in s["current"].get("finishes", [])
                       if op["slot"] == original_slot and op["item"] == o["name"]
                       and s["current"]["ids"][op["index"]] == op["key"]), {})
        if finish.get("line"):
            lines.append(finish["line"])
        for gem in s["current"].get("runes", []):
            if gem.get("augment") and gem["slot"] == original_slot:
                lines.extend(gem["pob_line"].splitlines() * gem["cnt"])
        if slot == "项链":
            oil = s["current"].get("anoint") or panel.oils.existing(o)
            if oil:
                mods.append(panel.oils.line(oil))
        if slot in panel.SLOTS:
            # Preserve base type and slot-dependent effects. Use local defence deltas
            # against the PoB base, rather than adding full armour on top of it.
            base = o.get("live_base_type") or panel.target(slot, o)["base_type"]
            english = base_map.get(base) or (base if re.fullmatch("[A-Za-z '()-]+", base) else "")
            if unique:
                english = unique[1]
            if not english:
                if n:
                    raise ValueError(f"无法映射{original_slot}的底材 {base}，未使用目标武器代替。")
                if any(
                    gem.get("augment") and gem.get("local") and gem["slot"] == original_slot
                    for gem in s["current"].get("runes", [])
                ):
                    raise ValueError("无法将局部增幅器绑定到" + original_slot)
                mods.extend(lines)
                continue
            local = []
            quality = finish.get("quality", 0)
            if slot == "主手武器" or (slot == "副手" and english not in defence_bases()):
                if "quality" not in finish:
                    for prop in o.get("props") or []:
                        match = re.fullmatch(r"品质[:：]\s*\+?(\d+)%", str(prop).strip())
                        if match:
                            quality = int(match[1])
                            break
                records = affixes.records(o["mods"], o.get("mod_ids"))
                for raw, record in zip(o["mods"], records):
                    if record.status in ("conditional", "conflict", "item"):
                        continue
                    if record.lines and record.lines[0].endswith(" to Spells"):
                        continue
                    line = pc._cn_mod_to_pob_en(raw)
                    if line and ("Damage" in line or "Attack Speed" in line or "Ignite" in line):
                        local.append(line)
                        for equivalent in panel.pe._cn_mods_to_pob_lines([raw]):
                            if equivalent in lines:
                                lines.remove(equivalent)
            # Do not add a second copy of the native base defence.
            if slot in ("头盔", "胸甲", "手套", "鞋子", "副手"):
                base_stats = defence_bases().get(english, {})
                for line in lines.copy():
                    m = re.fullmatch(r"\+(\d+) to (Armour|Evasion Rating|maximum Energy Shield)", line)
                    if not m:
                        continue
                    stat = {
                        "Armour": "Armour",
                        "Evasion Rating": "Evasion",
                        "maximum Energy Shield": "EnergyShield",
                    }[m[2]]
                    lines.remove(line)
                    delta = int(m[1]) - base_stats.get(stat, 0)
                    if delta:
                        local.append(f"{delta:+d} to {m[2]}")
            item = ET.SubElement(items, "Item", id=str(next_id))
            item.text = "\n".join(
                [
                    "",
                    "Rarity: UNIQUE" if unique else "Rarity: RARE",
                    unique[0] if unique else "P2F Locked",
                    english,
                    "Quality: " + str(quality),
                    "Implicits: 0",
                    *local,
                    *lines,
                    "",
                ]
            )
            label = panel.SLOTS[slot] + (ws.SUFFIX[n] if n else "")
            if label not in slots:
                slots[label] = ET.SubElement(active, "Slot", name=label)
            slots[label].set("itemId", str(next_id))
            next_id += 1
            continue
        if "武器宝石孔" in slot:
            weapon_mods[2 if "副手" in slot else 1].extend(lines)
        else:
            mods.extend(lines)
        if "珠宝" in slot and not lines:
            raise ValueError("无法转换已购珠宝词缀，未发布不完整的天赋树。")
    ctx = s["tree_context"]
    if ctx["jewels"]:
        if socket_ids(s) & set(ctx["jewel_ids"]):
            raise ValueError("现穿与采购珠宝孔重合，无法确定原珠宝对应位置。请同步实际穿戴后再算。")
        for jewel in ctx["jewels"]:
            raw = str(jewel).partition("：")[2].split(" ; ")
            lines = panel.pe._cn_mods_to_pob_lines(raw)
            if not lines:
                raise ValueError("未能读取现穿珠宝的有效词缀。")
            mods.extend(lines)
    # Shield socket changes and weapon jewels belong to the first pair only.
    if any(slot in ws.SWAPS and o["name"] != "空位" for slot, o in selected_gear(s)):
        from p2f_purchase_solver import RUNE

        for change in s["current"].get("placements", []):
            if change["slot"] != "副手" or "effect" in change:
                continue
            for _, _, name, amount, en in RUNE:
                if name in (change.get("old"), change["name"]):
                    delta = amount if name == change["name"] else -amount
                    weapon_mods[2].append(f"{delta:+d}% to {en} Resistance")
                    mods.append(f"{-delta:+d}% to {en} Resistance")
    mods.extend(s["current"].get("removed_rune_lines", []))
    # Keep group-one weapon modifiers on their actual item, away from the shared config.
    for gem in s["current"]["runes"]:
        if gem.get("augment"):
            continue
        if gem.get("slot_type") == "weapon":
            weapon_mods[1].append(gem["pob_line"])
        else:
            mods.append(gem["pob_line"])
    for hand, bonuses in weapon_mods.items():
        if not bonuses:
            continue
        target = slots.get(f"Weapon {hand}")
        item = items.find("Item[@id='{}']".format(target.get("itemId"))) if target is not None else None
        if item is None:
            raise ValueError("武器珠宝或符文缺少对应的锁定装备")
        item.text += "\n".join(bonuses) + "\n"
    return pc._inject_xml_tweaks(ET.tostring(root, encoding="unicode"), "\n".join(mods))


@getattr(pc, "warm_search", lambda fn: fn)
def calibrate_worn(s, char):
    """Anchor a one-order adjustment to actual worn gear and allocated nodes, never target equipment."""
    manual = s["manualRes"]
    tree = char.get("passive_tree") or {}
    ids = tree.get("node_ids") or []
    measured = str((char.get("panelStats") or {}).get("精魂", "")).isdigit()
    if not (manual or measured) or not ids or not s.get("xml") or s["tree_context"].get("error"):
        return
    baseline = dict(s, current={"ids": [""] * len(s["bundles"]), "runes": []}, resCorrection=[])
    root = ET.fromstring(locked_xml(baseline))
    spec = spec_of(root)
    spec.set("nodes", ",".join(map(str, ids)))
    for el in list(spec):
        if el.tag in ("URL", "Overrides") or el.tag.startswith("WeaponSet"):
            spec.remove(el)
    for key, values in (tree.get("weapon_set_nodes") or {}).items():
        if key in ("set1", "set2", "set3"):
            ET.SubElement(spec, "WeaponSet" + key[-1], nodes=",".join(map(str, values)))
    xml = ET.tostring(root, encoding="unicode")
    if tree.get("attr_choices"):
        xml = variant(xml, set(map(str, ids)), set(), tree["attr_choices"])
    group = int(root.find("Build").get("mainSocketGroup") or 1)
    if measured:
        scenarios = list(quests.candidates(xml, s["level"]))
        skills = char.get("skill_groups", [])
        result = pc.batch_what_if_pob_xml(
            xml, [{"id": k, "xml": x} for k, _, x in scenarios], main_skill_group=group, timeout_sec=15
        )
        rows = {k: v.get("stats", {}) for k, v in result.get("batch", {}).items()}
        flags, st = quests.select(rows, {k: f for k, f, _ in scenarios}, s, char)
        if not result.get("ok") or not st:
            return
        # Only replay the matched profile. An unavailable gem must not invalidate calibration.
        chosen = next(x for _, f, x in scenarios if f == flags)
        own = {}
        linked_detail = []
        trials = list(quests.defence_trials(xml, flags))
        batch = [{"id": k, "xml": x} for k, _, x in trials]
        try:
            linked = quests.with_live_links(chosen, skills)
            if linked:
                batch.append({"id": "linked", "xml": linked})
        except (OSError, KeyError, ValueError, TypeError):
            pass
        if batch:
            trial = pc.batch_what_if_pob_xml(chosen, batch, main_skill_group=group, timeout_sec=8)
            if trial.get("ok"):
                results = {k: v.get("stats", {}) for k, v in trial.get("batch", {}).items()}
                flags, st = quests.match_defence(char["panelStats"], st, flags, trials, results)
                own = results.get("linked", {})
                if own.get("P2FWeaponSet") == 1 and own.get("Spirit") == st.get("Spirit"):
                    linked_detail = trial["batch"]["linked"].get("spirit_reservations", [])
        known = {name for name, cost in quests.reservation(skills)}
        s["questFlags"] = flags
        from p2f_entry_transition import mismatch
        s["panelCheck"] = {
            "attributeConflict": mismatch(char["panelStats"], st),
            "observed": int(char["panelStats"]["精魂"]),
            "defences": [
                {"name": cn, "actual": char["panelStats"][cn], "pob": st[k]}
                for k, cn in (("Armour", "护甲"), ("EnergyShield", "能量护盾"))
                if char["panelStats"].get(cn) and k in st
            ],
            "total": st.get("Spirit"),
            "remaining": st.get("SpiritUnreserved"),
            "skills": quests.reservation(skills),
            "linkedReservations": linked_detail,
            "linkedBlock": own.get("EffectiveBlockChance") if own.get("P2FWeaponSet") == 1 else None,
            "wornES": st.get("EnergyShield"),
            "linked": own.get("SpiritUnreserved")
            if own.get("P2FWeaponSet") == 1 and own.get("Spirit") == st.get("Spirit")
            else None,
            "assumedQuality": any(g.get("quality") is None for g in skills if g.get("main") in known),
            "inferred": bool(flags),
        }
    else:
        result = pc.calculate_pob_xml_isolated(xml, main_skill_group=group, timeout_sec=15)
        st = result.get("stats") or {}
        if not result.get("ok") or st.get("P2FWeaponSet") != 1:
            return
    raw = dict(zip(resistance.KEYS, resistance.totals(st)))
    if any(raw[k] is None for k in manual):
        return
    s["rawWornRes"] = raw
    s["resCorrection"] = [
        f"{manual[k] - raw[k]:+g}% to {element} Resistance"
        for k, element in zip(resistance.KEYS, resistance.ELEMENTS)
        if k in manual and manual[k] != raw[k]
    ]


def variant(template, main, asc, choices):
    root = ET.fromstring(template)
    sp = spec_of(root)
    ids = main | asc
    sp.set("nodes", ",".join(sorted(ids)))
    # Keep group assignments on both regular and ascendancy nodes retained in the variant.
    for el in list(sp):
        if el.tag.startswith("WeaponSet"):
            el.set("nodes", ",".join(sorted(set(el.get("nodes", "").split(",")) & ids)))
        elif el.tag == "URL":
            sp.remove(el)
    overrides = sp.find("Overrides")
    if overrides is None:
        overrides = ET.SubElement(sp, "Overrides")
    for el in list(overrides):
        if el.tag == "AttributeOverride" or (el.get("nodeId") and el.get("nodeId") not in ids):
            overrides.remove(el)
    ET.SubElement(
        overrides,
        "AttributeOverride",
        **{
            a + "Nodes": ",".join(sorted(i for i, v in choices.items() if v == a and i in main))
            for a in ATTR
        },
    )
    return ET.tostring(root, encoding="unicode")


def deficits(s, stats, weapon_set=None):
    if any(k.title() not in stats for k in ATTR):
        raise ValueError("PoB 未返回完整力敏智，未发布天赋树。")
    values = {k: stats[k.title()] for k in ATTR}

    def gap(k, need, own):
        keys = ATTR if s["adaptive"] else [k]
        return max(0, need - max(values[t] - own.get(t, 0) for t in keys)) if need else 0

    result = {k: gap(k, int(s["extra"].get(k) or 0), {}) for k in ATTR}
    gear = dict(selected_gear(s))
    for slot, o in selected_gear(s):
        if weapon_set and ws.hand_set(slot) not in (None, weapon_set):
            continue
        if o["req"].get("req_level", 0) > s["level"]:
            raise ValueError(slot + "的等级要求超过角色等级。")
        for k in ATTR:
            own = dict(o["own"])
            for gem in s["current"].get("runes", []):
                if gem.get("augment") and gem["slot"] == slot:
                    for attr, amount in gem.get("stats", {}).items():
                        own[attr] = own.get(attr, 0) + amount * gem["cnt"]
            if not weapon_set and slot in ws.SWAPS:
                other = ws.SWAPS[ws.SWAPS.index(slot) ^ 1]
                own = {
                    a: sum(gear.get(hand, {}).get("own", {}).get(a, 0) for hand in ("主手武器", "副手"))
                    - gear.get(other, {}).get("own", {}).get(a, 0)
                    for a in ATTR
                }
            result[k] = max(result[k], gap(k, o["req"].get("req_" + k, 0), own))
    return result


def attribute_layouts(s, stats, choices, groups=None):
    """Derive a small set of allocations, then recheck each in PoB (including % multipliers)."""
    minimum = {}
    for a in ATTR:
        trial = dict(stats)
        count = list(choices.values()).count(a)
        trial[a.title()] -= 5 * count
        if groups:
            needs = []
            for n, row in groups.items():
                st = dict(row["stats"])
                st[a.title()] -= 5 * count
                needs.append(max(deficits(s, st, n)[a], st.get("Req" + a.title(), 0) - st[a.title()]))
            minimum[a] = math.ceil(max(needs) / 5)
        else:
            minimum[a] = math.ceil(deficits(s, trial)[a] / 5)
    spare = len(choices) - sum(minimum.values())
    if spare < 0:
        return []
    out = []
    for fav in ATTR:
        needed = dict(minimum)
        needed[fav] += spare
        layout = {}
        for i in sorted(choices):
            if needed[choices[i]]:
                layout[i] = choices[i]
                needed[choices[i]] -= 1
        for i in sorted(choices.keys() - layout.keys()):
            k = next(a for a in ATTR if needed[a])
            layout[i] = k
            needed[k] -= 1
        if layout not in out:
            out.append(layout)
    return out


def joint_plan(template, skill, keep):
    # Protect utility and unknown mechanics by default. Only rotate known damage links.
    from p2f_expert_pob import selected

    root = ET.fromstring(template)
    build = root.find("Build")
    if build is None or root.find("Skills") is None:
        return None
    group = int(build.get("mainSocketGroup", "0"))
    if not group:
        return None
    target = selected(root, group)
    gems = [g for g in target.findall("Gem") if g.get("enabled") != "false"]
    if not any(g.get("nameSpec") == skill for g in gems):
        return None
    allowed = r"(?:Elemental Armament|Elemental Penetration|Immolate|Rapid Attacks|Rapid Casting|Fire Attunement)(?: I{1,3})?"
    locked = [
        g.get("nameSpec") or g.get("skillId")
        for g in gems
        if g.get("skillId", "").startswith("Support") and not re.fullmatch(allowed, g.get("nameSpec", ""))
    ]
    if len(locked) == sum(g.get("skillId", "").startswith("Support") for g in gems):
        return None
    plan = supports.generate(
        root, group, selected, {"keep": locked + list(keep), "max_changes": 2}, adaptive=True
    )
    if plan:
        for cid, (ids, _) in list(plan["cases"].items()):
            added = set(ids) - set(plan["original"])
            if any(not re.fullmatch(allowed, plan["names"][i]) for i in added):
                del plan["cases"][cid]
    return plan


def joint_score(plans, rows):
    """Weighted geometric mean. Utility damage does not compete with the main attack."""
    total = weight = 0
    for plan in plans:
        n = plan["number"]
        row = rows[n]
        defense = math.log(row["ehp"])
        if plan["role"] == "输出":
            score = (math.log(row["dps"]) + defense) / 2
        elif plan["role"] == "位移":
            speed = row["stats"].get("EffectiveMovementSpeedMod") or 1
            score = (math.log(max(speed, 0.01)) + defense) / 2
        else:
            score = defense
        w = 2 if n == 1 else 1
        total += w * score
        weight += w
    return total / weight


# A running server may still hold the pre-worker calculator during an update.
@getattr(pc, "warm_search", lambda fn: fn)
def target_metrics(row, plan, level):
    """Reject silent weapon changes or a skill reindexed to a different gem."""
    stats = row.get("stats") or {}
    if row.get("main_skill") != plan["name"] or stats.get("P2FWeaponSet") != plan["number"]:
        return None
    dps, ehp = stats.get("CombinedDPS"), stats.get("TotalEHP")
    if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in (dps, ehp)):
        return None
    return dict(level=level, dps=round(dps), ehp=round(ehp), spirit=stats.get("SpiritUnreserved"))


def optimize(s, report=lambda message: None):
    budget = SearchBudget(40, 80)
    g, start, main, asc = graph_parts(s)
    ctx = s["tree_context"]
    seed = ctx["seed"]
    nodes = g["nodes"]
    reasons, optional, reviewed = policy.classify(s, main, nodes)
    active = policy.agreed(s)
    missing = active - main
    if missing:
        names = "、".join(nodes.get(i, {}).get("n") or i for i in sorted(missing))
        raise ValueError("已锁定装备触发额外核心需求，当前基准树缺少：" + names + "。请调整基准树后重算。")
    fixed = {i for i in main if not swappable(nodes[i])} | set(reasons)
    core = sorted(reasons)
    oil = s["current"].get("anoint") or panel.oils.existing(dict(selected_gear(s)).get("项链", {}))
    oil_node = oil.get("node_id") if oil else None
    raw_template = locked_xml(s)
    assignments = ws.nodes(ws.spec(ET.fromstring(raw_template)))
    for key, ids in assignments.items():
        fixed.update(set(ids) & main)
        missing_ids = set(ids) - main - asc
        if missing_ids:
            labels = "、".join(nodes.get(i, {}).get("n") or i for i in sorted(missing_ids))
            raise ValueError(f"预算树缺少第 {key[-1]} 组专属天赋 {labels}，请先核对武器组分配。")
    gear = {slot: o["name"] for slot, o in selected_gear(s) if o["name"] != "空位"}
    plans, skipped = ws.objectives(ET.fromstring(s.get("xml") or raw_template), gear, supports.skills())
    template = ws.switch(scenario_xml(raw_template, "常态"), plans[0])
    width = len(plans)
    report("正在联算 " + "、".join(f"第 {p['number']} 组·{p['role']}" for p in plans))
    preferred = set(ctx["current"]) | set(seed.get("priority_node_ids", []))
    if s.get("xml"):
        preferred.update(spec_of(ET.fromstring(s["xml"])).get("nodes", "").split(","))
    records = {}
    group = skill = None

    links = None
    templates = {"control": template}
    targets = {}
    original = ET.fromstring(s["xml"]) if s.get("xml") else None
    ref = bi.target_reference(original) if original is not None else {}
    target_sets = ws.describe(original)["weapons"] if ref else {}
    target_xml = scenario_xml(affixes.comparison_xml(s["xml"]), "常态") if ref else None
    visited = set()

    def evaluate(candidates, limit=1):
        nonlocal group, skill
        if budget.stop or not limit:
            return
        todo = {}
        for ids, layout, cid in candidates:
            # A second gate before Lua also covers future candidate generators.
            if (
                (oil_node in ids and oil_node not in main)
                or len(ids) != len(main)
                or not fixed <= ids
                or any(not swappable(nodes[i]) for i in ids ^ main)
            ):
                continue
            if ids != main and not connected(ids, start, g["_adj"]):
                continue
            if any(layout.get(i) != initial[i] for i in fixed if i in initial):
                continue
            sig = (tuple(sorted(ids)), tuple(sorted(layout.items())), cid)
            if sig not in visited:
                todo[sig] = (ids, layout, cid)
                if len(todo) >= limit:
                    break
        if not todo:
            return
        scenarios = [
            {"id": str(j), "xml": variant(templates[cid], ids, asc, layout)}
            for j, (ids, layout, cid) in enumerate(todo.values())
        ]
        batches = {}
        for plan in plans:
            n = plan["number"]
            batch = scenarios if n == 1 else [dict(sc, xml=ws.switch(sc["xml"], plan)) for sc in scenarios]
            # One reference per set in the baseline batch. Never enter the search pool.
            if not visited and target_xml and plan["name"] and ws.HANDS[n][0] in target_sets:
                batch = [*batch, {"id": "target", "xml": ws.switch(target_xml, plan)}]
            result = budget.run(batch[0]["xml"], batch, main_skill_group=plan["group"])
            if not result:
                return
            actual = result.get("main_skill")
            # PoB removes stale granted skills on load. A reindexed skill must be unique.
            if plan["name"] and result.get("main_skill_group") != plan["group"]:
                matches = [
                    r
                    for r in ws.describe(ET.fromstring(batch[0]["xml"]))["groups"]
                    if r["skill"] == actual and r["enabled"] and r["flags"].get(n, True)
                ]
                if len(matches) != 1:
                    raise ValueError(f"第 {n} 组技能重排后无法唯一定位 {actual}。")
            if plan["name"] and actual != plan["name"]:
                raise ValueError(
                    f"第 {n} 组 PoB 技能不匹配，预期 {plan['name']}，实际 {actual}，已停止跨组比较。"
                )
            if n == 1:
                if skill and skill != actual:
                    raise ValueError("主技能变化，已停止比较。")
                group, skill = result.get("main_skill_group"), actual
            batches[n] = result["batch"]
            if "target" in batches[n]:
                targets[n] = target_metrics(batches[n]["target"], plan, ref["level"])
        for j, (sig, (ids, layout, cid)) in enumerate(todo.items()):
            visited.add(sig)
            rows = {}
            for plan in plans:
                n = plan["number"]
                row = batches[n].get(str(j))
                if not row or row.get("main_skill", skill) != (plan["name"] or skill):
                    break
                st = row.get("stats", {})
                if st.get("P2FWeaponSet", n if width == 1 else None) != n:
                    raise ValueError(f"PoB 未按第 {n} 组计算，已停止比较。")
                if (
                    cid != "control"
                    and plan["group"] == plans[0]["group"]
                    and not supports.confirmed(links, cid, row, skill)
                ):
                    break
                dps, ehp = st.get("CombinedDPS", row.get("dps_after", 0)), row.get("ehp_after", 0)
                if (
                    not all(math.isfinite(v) for v in (dps, ehp))
                    or ehp <= 0
                    or (plan["role"] == "输出" and dps <= 0)
                ):
                    break
                rows[n] = {"stats": st, "dps": dps, "ehp": ehp}
            if len(rows) != width:
                continue
            gaps = {a: 0 for a in ATTR}
            for n, row in rows.items():
                st = row["stats"]
                need = deficits(s, st, n)
                row["gaps"] = {a: max(need[a], st.get("Req" + a.title(), 0) - st[a.title()]) for a in ATTR}
                for a in ATTR:
                    gaps[a] = max(gaps[a], row["gaps"][a])
            spirit = min(row["stats"].get("SpiritUnreserved", 0) for row in rows.values())
            if cid != "control" and (spirit < 0 or any(gaps.values())):
                continue
            st = rows[1]["stats"]
            dps, ehp = rows[1]["dps"], rows[1]["ehp"]
            records[sig] = {
                "ids": ids,
                "cid": cid,
                "template": templates[cid],
                "layout": layout,
                "gaps": gaps,
                "stats": st,
                "dps": dps,
                "ehp": ehp,
                "groups": rows,
                "spirit": spirit,
                "score": joint_score(plans, rows),
            }

    report("正在校验锁定装备与基准天赋")
    initial = bi._fill_attr_choices_for_plan(sorted(main), g["nodes"], attributes.layout(seed, s["current"]), {})
    evaluate([(main, initial, "control")])
    if not records:
        raise ValueError(budget.stop or "未获得全部武器组的有效 PoB 基线，请检查技能、武器和配置。")
    base = next(iter(records.values()))
    report(f"已锁定 {len(core)} 个机制或基石节点，正在比较收益大点、路径与属性")
    layouts = attribute_layouts(s, base["stats"], initial, base["groups"])
    choices = layouts[0] if any(base["gaps"].values()) and layouts else initial

    def around(ids, attrs, cid):
        return [
            (trial, bi._fill_attr_choices_for_plan(sorted(trial), g["nodes"], attrs, {}), cid)
            for trial in interleave(
                branch_trials(g, start, ids, fixed, preferred),
                neighbors(g, start, ids, limit=18, locked=fixed),
            )
        ]

    links = joint_plan(template, skill, s.get("keep_supports", [])) if plans[0]["role"] == "输出" else None
    if links:
        for cid, (_, root) in links["cases"].items():
            if cid != "control":
                templates[cid] = ET.tostring(root, encoding="unicode")
    review = 2 * (len(CONDITIONS) - 1)
    # Every group starts a separate pinned baseline. Leave headroom for those calls.
    if width > 1:
        review += 3 * width
    evaluate(
        [(main, a, "control") for a in layouts] + [(main, choices, c) for c in templates],
        budget.capacity(10 * width, review) // width,
    )

    def protects_res(r):
        return all(
            row["stats"].get(k, 0) >= min(75, base["groups"][n]["stats"].get(k, 0))
            for n, row in r["groups"].items()
            for k in ("FireResist", "ColdResist", "LightningResist")
        )

    def rank(r):
        return (
            protects_res(r),
            -sum(r["gaps"].values()),
            min(0, r["spirit"]),
            r["score"],
        )

    best = max(records.values(), key=rank)
    stale = 0
    for turn in range(3):
        size = budget.capacity(18 * width, review) // width
        if not size or (width > 1 and turn > 0 and size < 4):
            budget.reason = "预留最终复核时间"
            break
        report(f"第 {turn + 1} 轮 · 复核天赋路径、属性和辅助组合")
        parents = beam(records.values(), rank)
        if all(p["cid"] != "control" for p in parents):
            parents.append(max((r for r in records.values() if r["cid"] == "control"), key=rank))
        streams = []
        for r in parents:
            ids, attrs, cid = r["ids"], r["layout"], r["cid"]
            branches = around(ids, attrs, cid)
            layouts = [(ids, a, cid) for a in attribute_layouts(s, r["stats"], attrs, r["groups"])]
            swaps = [(ids, attrs, c) for c in templates if c != cid]
            streams.append(interleave(layouts, branches, swaps))
        previous = len(visited)
        evaluate(interleave(*streams), size)
        if previous == len(visited):
            break
        new = max(records.values(), key=rank)
        stale = (
            stale + 1
            if rank(new)[:-1] == rank(best)[:-1] and new["score"] - best["score"] < math.log(1.005)
            else 0
        )
        best = new
        if stale >= 2:
            budget.reason = "连续两轮提升不足0.5%"
            break
    if any(best["gaps"].values()):
        failed = []
        for n, row in best["groups"].items():
            missing = [f"{label} {row['gaps'][a]:g}" for a, label in zip(ATTR, "力敏智") if row["gaps"][a]]
            spirit = row["stats"].get("SpiritUnreserved", 0)
            if spirit < 0:
                missing.append(f"精魂 {-spirit:g}")
            if missing:
                failed.append(f"第 {n} 组缺" + "、".join(missing))
        status = budget.stop or budget.reason or "已测方案未通过穿戴检查"
        raise ValueError(status + "，无法判定无解。保持各组三抗时，当前候选" + "；".join(failed + skipped))
    report("正在分别复核贫血、近期击杀与重晕条件收益")
    scenarios = conditional_results(template, asc, base, best, group, skill, budget)
    ids = best["ids"]
    current = set(ctx["current"])
    plan = dict(
        seed,
        source="pob_purchase",
        anoint=oil_node,
        weapon_set_nodes=assignments,
        node_ids=sorted(ids) + sorted(asc),
        attr_choices=best["layout"],
        spent_main=len(ids),
        refund_count=len(current - ids),
        add_count=len(ids - current),
        label=f"PoB 实算 · Lv.{s['level']} · {len(ids)} 点",
    )

    def metrics(row):
        return {
            "dps": row["dps"],
            "ehp": row["ehp"],
            "spirit": row["stats"].get("SpiritUnreserved"),
            "movement": row["stats"].get("EffectiveMovementSpeedMod"),
            "attrs": [row["stats"][a.title()] for a in ATTR],
            "res": [row["stats"].get(a + "Resist") for a in resistance.ELEMENTS],
            "resTotal": resistance.totals(row["stats"]),
        }

    if best["cid"] != "control":
        plan["requiredSupports"] = [links["names"][i] for i in links["cases"][best["cid"]][0]]
    return {
        "spirit": best["spirit"],
        "weaponWarnings": skipped,
        "weaponGroups": [
            dict(
                plan,
                target=targets.get(plan["number"]),
                before=metrics(base["groups"][plan["number"]]),
                after=metrics(best["groups"][plan["number"]]),
            )
            for plan in plans
        ],
        "jointTested": sum(1 for sig in visited if sig[-1] != "control"),
        "plan": plan,
        "before": metrics(base),
        "after": metrics(best),
        "lockedCore": [(nodes[i].get("n") or i) + " · " + reasons[i] for i in core],
        "reviewed": reviewed,
        "optional": [nodes[i]["n"] for i in optional],
        "testedNotables": [
            nodes[i]["n"]
            for i in sorted(set.union(*(main ^ r["ids"] for r in records.values())))
            if policy.notable(nodes[i])
        ],
        "swappedOut": [nodes[i]["n"] for i in sorted(main - ids) if policy.notable(nodes[i])],
        "swappedIn": [nodes[i]["n"] for i in sorted(ids - main) if policy.notable(nodes[i])],
        "scenarios": scenarios,
        "tested": len(records),
        "search": budget.status(),
        "feasible": sum(protects_res(r) and not any(r["gaps"].values()) for r in records.values()),
        "skill": skill,
        "group": group,
        "added": sorted(ids - current),
        "removed": sorted(current - ids),
    }


def publish(s, result):
    """Keep another imported build's global tree untouched."""
    if (result.get("spirit") or 0) < 0:
        return
    xml_path = ROOT / "last_pob_debug.xml"
    if not xml_path.exists() or xml_path.read_text(encoding="utf8") != s["xml"]:
        return
    plan = result["plan"]
    with bi._EXT_LOCK:
        path = ROOT / "last_ai_tree_plan.json"
        tmp = path.with_suffix(".purchase.tmp")
        tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf8")
        tmp.replace(path)
        bi._EXT_TREE_PLAN_SEQ += 1
        bi._EXT_TREE_PLAN_LATEST = {**plan, "seq": bi._EXT_TREE_PLAN_SEQ, "ts": time.time()}
