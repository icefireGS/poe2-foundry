"""Comparable bases for shortlisting. Never alter actual mods, prices or wearable stats."""
import re
import xml.etree.ElementTree as ET

import p2f_affix_rules as rules
import p2f_affix_pools as pools
import p2f_purchase_evidence as evidence
import p2f_weapon_market as weapons
import p2f_weapon_sets as ws

DEF = {"armour": "护甲", "evasion": "闪避", "es": "能量护盾"}
JEWELRY = ("左戒", "右戒", "项链")
CATALYST = {"生命": "生命", "血肉": "生命", "魔力": "魔力", "物理": "物理", "火焰": "火焰",
            "冰霜": "冰霜", "闪电": "闪电", "混沌": "混沌", "属性": "力量|敏捷|智慧|全属性",
            "防御": "护甲|闪避|能量护盾", "抗性": "抗性"}


def capacity(item, entry):
    """Only count authoritative mod groups. One group may have multiple display lines."""
    if str(item.get("rarity")).lower() != "rare" or any(item.get(k) for k in
            ("corrupted", "mirrored", "duplicated", "sanctified", "fracturedMods", "desecratedMods", "craftedMods")):
        return
    extended = item.get("extended")
    grouped = extended.get("mods") if isinstance(extended, dict) else None
    groups = grouped.get("explicit") if isinstance(grouped, dict) else None
    if groups is None:
        # CN Trade2 repeats one hybrid mod under each of its displayed stats.
        unique = {}
        for line in item.get("explicitMods") or []:
            if not isinstance(line, dict) or not line.get("mods"):
                return
            for part in line["mods"]:
                if not isinstance(part, dict) or not part.get("name"):
                    return
                unique[part["name"], part.get("tier"), part.get("level")] = part
        groups = list(unique.values())
    if not isinstance(groups, list) or not groups:
        return
    tiers = [str(g.get("tier", "")) for g in groups if isinstance(g, dict)]
    if len(tiers) != len(groups) or not all(re.fullmatch("[PS][0-9]+", tier) for tier in tiers):
        return
    p, s, total = rules.limits(dict(entry, rarity="rare"))
    p -= sum(t.startswith("P") for t in tiers)
    s -= sum(t.startswith("S") for t in tiers)
    if min(p, s) >= 0 and len(tiers) <= total:
        return dict(prefix=p, suffix=s)


def standard(slot, o):
    """Estimate a zero-quality comparison without known local rune effects."""
    from p2f_wegame_importer import item_quality
    props = o.get("props") or []
    q = item_quality(props) or o.get("item_quality") or 0
    if isinstance(q, str):
        if not re.fullmatch(r"\+?\d+%?", q.strip()):
            return dict(uncertain=True, quality=0, runes=0)
        q = int(q.strip().rstrip("%"))
    mods = o.get("mods") or []
    runes = list(o.get("rune_mods") or [])
    regular, lines = [], []
    meta = o.get("mod_meta") or []
    for i, raw in enumerate(mods):
        if raw.startswith("[符文]") or (i < len(meta) and meta[i].get("field") == "runeMods"):
            lines.append(raw.removeprefix("[符文]").strip())
        elif not meta and raw in runes:
            lines.append(raw)
            runes.remove(raw)
        else:
            regular.append(raw)
    info = dict(quality=q, runes=len(lines))
    if o.get("socketed_items") and not lines and o.get("socket_kind") != "jewel":
        info["uncertain"] = True
    if slot in JEWELRY:
        kind = next((v for v in props if re.search("品质|催化剂|Quality", str(v))), "")
        tags = next((pattern for token, pattern in CATALYST.items() if token in str(kind)), "")
        if q and not tags:
            info["uncertain"] = True
        if q and tags:
            # The original integer can be ambiguous due to rounding; never use this for floors.
            def undo(line):
                if not re.search(tags, line) or re.search("每|若|时|等级|条件", line):
                    return line
                return re.sub(r"\d+(?:\.\d+)?", lambda m: f"{float(m[0])/(1+q/100):.2f}".rstrip("0").rstrip("."), line)
            info["base_mods"] = [undo(line) for line in regular]
            if not any(re.search(tags, line) for line in regular):
                info["uncertain"] = True
        return info
    if any("品质" in line for line in mods):
        info["uncertain"] = True
        return info
    raw = dict(o.get("def_props") or {})
    for prop in props:
        for k, label in DEF.items():
            m = re.match(label+r"(?:值)?[:：]\s*(\d+)", str(prop))
            if m:
                raw[k] = int(m[1])
    def factor(label):
        def increased(seq):
            return sum(float(m[1]) for line in seq if (m := re.fullmatch(
                r"(?:护甲|闪避值?|能量护盾|物理伤害|攻击速度|与|和|、)+提高\s*(\d+(?:\.\d+)?)%", line))
                and label in line)
        base = 100 + increased(regular)
        return base / (base + increased(lines))
    if any(re.search(r"附加|护甲|能量护盾|闪避|攻击速度|物理伤害", line)
           and not re.fullmatch(r"(?:护甲|闪避值?|能量护盾|物理伤害|攻击速度|与|和|、)+提高\s*\d+%", line)
           and not re.fullmatch(r"附加\s*\d+\s*[-–至]\s*\d+\s*(火焰|冰霜|闪电|混沌)伤害", line)
           for line in lines):
        info["uncertain"] = True
    for k, label in DEF.items():
        if raw.get(k):
            info[k] = round(raw[k] * factor(label) / (1 + q/100), 1)
    weapon = o.get("weapon") or weapons.panel(props)
    if weapon and weapon.get("aps"):
        speed = factor("攻击速度")
        phys = weapon.get("pdps", 0) * factor("物理伤害") / (1+q/100)
        elem = weapon.get("edps", 0)
        chaos = weapon.get("chaos", 0)
        for line in lines:
            m = re.fullmatch(r"附加\s*(\d+)\s*[-–至]\s*(\d+)\s*(火焰|冰霜|闪电|混沌)伤害", line)
            if m:
                delta = (int(m[1])+int(m[2])) * weapon["aps"] / 2
                if m[3] == "混沌":
                    chaos -= delta
                else:
                    elem -= delta
            elif "物理伤害" in line and "附加" in line:
                info["uncertain"] = True
        info.update(pdps=round(phys*speed, 2), dps=round((phys+max(0,elem)+max(0,chaos))*speed, 2))
    return info


def evaluate(s, b, o):
    slot = b["slot"]
    profile = s["profile"]
    local = pools.for_item(profile, dict(b["entry"], slot=slot, name=o.get("name"),
                          rarity=o.get("rarity") or b["entry"].get("rarity"),
                          base_type=o.get("live_base_type") or b["entry"].get("base_type")))
    stats = local.get("item_stats") or {}
    ref = standard(slot, o)
    mods = o.get("mods") or []
    ids = o.get("mod_ids") or []
    rows, seen = [], set()
    meta = o.get("mod_meta") or []
    bonus = 0
    for i, line in enumerate(mods):
        tier = meta[i].get("tier_raw") if i < len(meta) else ""
        hit = pools.matching_ids(stats, [line], ids[i:i+1])
        sid = next(iter(hit), None)
        stat = stats.get(sid)
        if not stat or sid in seen:
            rows.append(dict(text=line, tier=tier, reason="已合并" if stat else "未映射权重"))
            continue
        seen.add(sid)
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", line)]
        amount = sum(nums)/len(nums) if nums else 0
        scale = min(1.2, amount/stat["roll"]) if stat["roll"] and amount else 1
        weight = stat["weight"]
        if not stat.get("key") and weight and str(o.get("rarity")).lower() != "unique":
            # Replace the constant six-point expert bonus with a roll-aware bonus.
            bonus += 6 * weight * (scale-1)
        rows.append(dict(text=line, tier=tier, side=stat["side"], weight=weight, scale=round(scale, 2),
                         reason=stat.get("reason") or ("构筑" if weight else "无额外加权")))
    space = o.get("capacity")
    potential = 0
    if space and stats and not any(o.get(k) for k in ("mirrored", "corrupted", "sanctified")):
        used = {family for sid in seen for family in stats[sid].get("families", [])}
        for key, side in (("prefix", "前缀"), ("suffix", "后缀")):
            if space[key] and any(r["side"] == side and r["weight"] > 0 and sid not in seen
                                  and not used.intersection(r.get("families", [])) for sid, r in stats.items()):
                potential += .5
    return dict(reference=ref, rows=rows, space=space, potential=potential, correction=round(bonus, 2))


def comparison_copy(slot, o):
    """Zero-quality, socket-neutral trial only. Never feed it to the constraint solver."""
    ref = o["fit"]["reference"]
    if ref.get("uncertain"):
        return None
    if not (ref["quality"] or ref["runes"]):
        return o
    keys = o.get("mod_ids") or []
    meta = o.get("mod_meta") or []
    clean, ids = [], []
    for i, line in enumerate(o["mods"]):
        if line.startswith("[符文]") or (i < len(meta) and meta[i].get("field") == "runeMods"):
            continue
        clean.append(line)
        ids.append(keys[i] if i < len(keys) else None)
    if len(o["mods"]) - len(clean) != ref["runes"]:
        return None
    props = [v for v in o.get("props") or [] if not re.match(r"品质|质量|Quality|催化剂|Catalyst|护甲[:：]|闪避值?[:：]|能量护盾[:：]", v)]
    return dict(o, mods=ref.get("base_mods", clean), mod_ids=ids, props=props, item_quality=0,
                def_props={k: round(ref[k]) for k in DEF if k in ref}, rune_mods=[])


def score(o, base, goal):
    fit = o.get("fit") or {}
    value = base + fit.get("correction", 0)
    attack = {"offense": .8, "defense": .2}.get(goal, .5)
    if fit.get("trial"):
        # Blend, don't add a second copy of all the local damage/defence modifiers.
        def weighted(row):
            return attack * row["dps"] + (1-attack) * row["ehp"]
        gain = weighted(fit["trial"])
        if fit.get("equal"):
            gain = .75 * gain + .25 * weighted(fit["equal"])
        value = .45 * value + .55 * (fit["baseline"] + max(-60, min(90, 3*gain)))
    return value + fit.get("potential", 0)


def prioritize_coverage(goal):
    # Preserve the native defence shortlist. Extra offensive probes can otherwise
    # crowd out the highest EHP combination in the bounded beam.
    return goal in ("offense", "balanced", "value")


def coverage_probes(s, bundle, offers):
    """Pick a feasible swap and a gap repair from the same live pool as the solver."""
    from p2f_purchase_solver import ATTR, RES, spent, units
    from p2f_joint_search import mechanisms

    if not offers or bundle.get("lock") is not None:
        return []
    funds = None if s.get("budget") is None else s["budget"] - spent(s)
    unavailable = set(s.get("paid", {})) | set(s.get("excluded", []))
    base = dict(s["base"])
    targets = {
        **dict.fromkeys(RES[:3], 75),
        "chaos": min(75, base.get("chaos", 0)),
        **(s.get("extra") or {}),
        **(s.get("floors") or {}),
    }
    for b in s["bundles"]:
        if b["slot"] in ws.SWAPS:
            continue
        old = b["options"][b["lock"] or ""]
        if b["lock"]:
            for k, v in old.get("delta", {}).items():
                base[k] = base.get(k, 0) + v
        if b is not bundle:
            for k in ATTR:
                targets[k] = max(targets.get(k) or 0, old.get("req", {}).get("req_" + k) or 0)
    ranked = []
    for key, o in offers:
        cost = units(o.get("price_ex"))
        req = o.get("req") or {}
        if (
            not key
            or key in unavailable
            or o.get("stale_reserved")
            or (funds is not None and cost > funds)
            or (s.get("level") and (req.get("req_level") or 0) > s["level"])
        ):
            continue
        gaps = []
        for k in ATTR + RES:
            floor = targets.get(k) or 0
            if k in ATTR and req.get("req_" + k):
                floor = max(floor, req["req_" + k] + o.get("own", {}).get(k, 0))
            gaps.append(max(0, floor - base.get(k, 0) - o.get("delta", {}).get(k, 0)))
        if mechanisms({"bundles": [bundle]}, {"ids": [key]}):
            continue
        ranked.append((key, sum(gaps), o.get("quality", 0), cost))
    if not ranked:
        return []
    # Keep the absolute best coverage and an economical option with similar coverage.
    best = min(ranked, key=lambda r: (r[1], -r[2], r[3], r[0]))
    close = [r for r in ranked if r[1] <= best[1] + 5 and r[2] >= best[2] - 10]
    cheap = min(close, key=lambda r: (r[3], r[1], -r[2], r[0]))
    return list(dict.fromkeys((best[0], cheap[0])))


def rate(s):
    """One bounded native batch. Preserve ordinary scoring when a slot cannot be represented."""
    import p2f_tree_optimizer as tree
    import p2f_anoint as oils
    import p2f_purchase_attributes as attributes
    from p2f_purchase_solver import solve, option_score, spent, units
    seed = (s.get("tree_context") or {}).get("seed")
    groups = []
    for i, b in enumerate(s["bundles"]):
        slot = b["slot"]
        if b["lock"] is not None or slot in ws.SWAPS or "珠宝" in slot or b["entry"].get("swap_role"):
            continue
        offers = []
        for key, o in b["options"].items():
            o.pop("fit", None)
            if key in s["excluded"] or not o.get("mods") or not o.get("rarity"):
                continue
            fit = o["fit"] = evaluate(s, b, o)
            if slot == "项链" and (oil := oils.existing(o)):
                fit["oil"] = oil["name"]
            if (
                key
                and key not in s["paid"]
                and not o.get("stale_reserved")
                and (not s.get("level") or (o.get("req", {}).get("req_level") or 0) <= s["level"])
                and (s["budget"] is None or spent(s) + units(o.get("price_ex")) <= s["budget"])
            ):
                offers.append((key, o))
        if not offers:
            continue
        # Same-base comparison is a shortlist hint, never a hypothetical item to equip.
        weights = s["profile"].get("stat_weights", {})
        for _, o in offers:
            ref = o["fit"]["reference"]
            if not ref.get("uncertain"):
                o["fit"]["defence"] = round(sum(ref.get(k, 0) * weights.get(k, 0) * factor
                                              for k, factor in (("armour", .015), ("evasion", .022), ("es", .08))), 2)
        def best(metric):
            return max(offers, key=lambda pair: metric(pair[1]))[0]
        priority = [best(lambda o: o.get("quality", 0)), best(lambda o: o.get("offense_score", 0)),
                    best(lambda o: o.get("defense_score", 0)), best(lambda o: -o["price_ex"])]
        if slot == "项链":
            priority.insert(0, best(lambda o: (bool(o["fit"].get("oil")), o.get("quality", 0))))
        if slot in JEWELRY:
            priority.insert(0, best(lambda o: sum(r.get("weight", 0)*r.get("scale", 0)
                                                 for r in o["fit"]["rows"])))
        if slot in ("主手武器", "副手"):
            for metric in ("pdps", "dps"):
                priority.insert(0, best(lambda o: o["fit"]["reference"].get(metric, 0)))
        if slot in ("头盔", "胸甲", "鞋子", "手套", "副手"):
            priority.insert(1, best(lambda o: o["fit"].get("defence", 0)))
            for k in DEF:
                priority.append(best(lambda o: o["fit"]["reference"].get(k, 0)))
        if s["profile"].get("search_depth") == "high":
            priority.extend(k for k, _ in sorted(offers, key=lambda pair: -pair[1].get("quality", 0))[:12])
        from p2f_search_planner import probe_order
        regular, focused = probe_order(offers)
        if regular and focused:
            priority[:0] = [regular[0][0], focused[0][0]]
        continuity = [k for k, o in offers if o.get("continuity_probe")]
        if continuity:
            priority[:0] = continuity[:2]
            priority.extend(continuity[2:6])
        if slot not in ("主手武器", "副手") and prioritize_coverage(s.get("goal")):
            priority[1:1] = coverage_probes(s, b, offers)
        # Reserve one trial for a budget-efficient alternative before the long tail.
        if s.get("budget") and len(offers)>1:
            import math
            ceiling = (s["budget"] - spent(s)) / 10
            if ceiling > 0:
                value_key = best(lambda o: max(0, option_score(s,b,o,s["goal"])) /
                                 math.sqrt(max(.02, o.get("price_ex",0)/ceiling)))
                priority.insert(2, value_key)
        import p2f_premium
        high=p2f_premium.probe_keys(s,offers)
        if high:
            ordinary=[(k,o) for k,o in offers if not o.get("premium")]
            if ordinary:
                anchor=max(ordinary,key=lambda pair: option_score(s,b,pair[1],s["goal"]))[0]
                priority[:0]=[anchor,*high]
            else:
                priority[1:1]=high
        groups.append((i, list(dict.fromkeys(priority))))
    if not groups or not seed or not s.get("xml"):
        return
    control = solve(s)
    if not control or control.get("changes"):
        return
    def xml(plan, bundles):
        return tree.variant(tree.locked_xml(dict(s, current=plan, bundles=bundles)),
                            set(map(str, seed["node_ids"])), set(), attributes.layout(seed, plan))

    # Freeze other slots to the same provisional kit, including the other ring.
    plan = dict(control, runes=[], removed_rune_lines=[], finishes=[])
    bundles = s["bundles"]
    base = xml(plan, bundles)
    trials = [dict(id="control", xml=base)]
    cases = {}
    for i, keys in groups:
        picked = control["ids"][i]
        if picked:
            keys.insert(0, picked)
        keys[:] = list(dict.fromkeys(["", *keys]))
    from p2f_purchase_depth import budget
    effort = budget(s.get("profile"))
    for depth in range(max(len(keys) for _,keys in groups) if effort.swap_cases > 24 else 9):
        for i, keys in groups:
            if depth >= len(keys) or len(cases) >= effort.swap_cases:
                continue
            key = keys[depth]
            selected = plan["ids"].copy()
            selected[i] = key
            if key and selected.count(key) > 1:
                continue
            trial = dict(plan, ids=selected)
            o = bundles[i]["options"][key]
            token = f"gear{i}_{depth}"
            try:
                actual = xml(trial, bundles)
                label = "control" if actual == base else token
                if label == token:
                    trials.append(dict(id=token, xml=actual))
                cases[i, key] = [label, None]
                clean = comparison_copy(bundles[i]["slot"], o) if o.get("fit") else o
                if clean is o:
                    cases[i, key][1] = label
                elif clean is not None:
                    copy = list(bundles)
                    copy[i] = dict(copy[i], options={**copy[i]["options"], key: clean})
                    normalized = xml(trial, copy)
                    trials.append(dict(id=token+"clean", xml=normalized))
                    cases[i, key][1] = token+"clean"
            except (ValueError, KeyError, ET.ParseError):
                continue
    if len(trials) < 2:
        return
    result = evidence.batch(base, trials, timeout_sec=effort.swap_seconds)
    if not result.get("ok"):
        return
    rows = result["batch"]
    for (i, key), labels in cases.items():
        if not key or (i, "") not in cases:
            continue
        b = bundles[i]
        fit = b["options"][key].get("fit")
        if not fit:
            continue
        fit["baseline"] = option_score(s, b, b["options"][""], s["goal"])
        for name, ref, token in zip(("trial", "equal"), cases[i, ""], labels):
            change = evidence.gain(rows.get(ref, {}), rows.get(token, {}))
            if change:
                fit[name] = dict(dps=round(change[0], 3), ehp=round(change[1], 3))
                if name == "trial":
                    fit["swap_risk"] = evidence.swap_risk(rows[ref], rows[token])
                    fit["mana_delta"] = evidence.mana_delta(rows[ref], rows[token])
                    from p2f_joint_search import deficits
                    fit["swap_gaps"] = deficits(rows[ref], rows[token])
